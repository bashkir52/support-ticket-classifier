from uuid import uuid4

import pytest
from argon2 import PasswordHasher
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from sqlalchemy.orm.exc import StaleDataError

from app.db.models import (
    Category, ClassificationResult, ClassificationStatus, HistoryAction, Impact,
    Priority, Role, RoutingReason, SupportQueue, Ticket, TicketHistory, User,
)
from tools.create_admin import create_admin
from tools.init_db import initialize_database


def test_initialize_database_is_repeatable_and_keeps_changes(database):
    with database.begin():
        database.execute(text("UPDATE settings SET confidence_threshold = 0.8"))
        database.execute(text("UPDATE categories SET name = 'Оплата' WHERE code = 'payments'"))
    inspector = inspect(database)
    with database.begin():
        initialize_database(database)
        assert set(inspector.get_table_names(schema=database.scalar(text("SELECT current_schema()")))) == {
            "users", "sessions", "support_queues", "categories", "tickets",
            "classification_results", "ticket_history", "settings", "audit_events",
        }
        assert database.scalar(text("SELECT count(*) FROM support_queues")) == 4
        assert database.scalar(text("SELECT count(*) FROM categories")) == 3
        assert database.scalar(text("SELECT confidence_threshold FROM settings WHERE id = 1")) == 0.8
        assert database.execute(text(
            "SELECT c.name, q.code FROM categories c JOIN support_queues q ON q.id = c.queue_id "
            "WHERE c.code = 'payments'"
        )).one() == ("Оплата", "payments_support")


@pytest.mark.parametrize(("statement", "sqlstate"), [
    ("UPDATE settings SET confidence_threshold = 1.1 WHERE id = 1", "23514"),
    ("UPDATE categories SET queue_id = -1 WHERE code = 'account'", "23503"),
    ("INSERT INTO users (login, display_name, password_hash, role) VALUES "
     "('duplicate', 'Первый', 'fixture', 'client'), ('duplicate', 'Второй', 'fixture', 'client')", "23505"),
])
def test_postgres_rejects_invalid_records(database, statement, sqlstate):
    with pytest.raises(IntegrityError) as error, database.begin():
        database.execute(text(statement))
    assert error.value.orig.sqlstate == sqlstate


def test_review_keeps_initial_prediction_and_history(database):
    with Session(database) as db, db.begin():
        client = User(login=uuid4().hex, display_name="Клиент", password_hash="fixture", role=Role.CLIENT)
        employee = User(login=uuid4().hex, display_name="Сотрудник", password_hash="fixture", role=Role.SUPPORT)
        predicted = db.scalar(select(Category).where(Category.code == "account"))
        final = db.scalar(select(Category).where(Category.code == "payments"))
        manual = db.scalar(select(SupportQueue).where(SupportQueue.code == "manual_review"))
        ticket = Ticket(client=client, text="Оплата не отображается в аккаунте", impact=Impact.PARTIAL,
                        priority=Priority.MEDIUM, queue=manual, status=ClassificationStatus.NEEDS_REVIEW)
        ticket.prediction = ClassificationResult(
            predicted_category=predicted, predicted_code="account", predicted_name="Аккаунт",
            confidence=0.52, threshold_used=0.65, model_version="test",
            routing_reason=RoutingReason.LOW_CONFIDENCE,
        )
        db.add_all([ticket, employee])
        db.flush()
        ticket_id, employee_id = ticket.id, employee.id
        final_id = final.id

    with Session(database) as db, db.begin():
        ticket = db.get(Ticket, ticket_id)
        category = db.get(Category, final_id)
        ticket.queue = category.queue
        ticket.category = category
        ticket.status = ClassificationStatus.REVIEWED
        ticket.history.append(TicketHistory(
            actor_id=employee_id, action=HistoryAction.CORRECTED,
            reason="Проблема связана с оплатой",
            before_state={"status": "needs_review", "category_code": None},
            after_state={"status": "reviewed", "category_code": "payments"},
        ))

    with Session(database) as db, db.begin():
        ticket = db.get(Ticket, ticket_id)
        assert ticket.category.code == "payments"
        assert ticket.queue.code == "payments_support"
        assert ticket.prediction.predicted_code == "account"
        assert ticket.prediction.confidence == 0.52
        assert ticket.version == 2
        assert ticket.history[0].actor_id == employee_id
        assert ticket.history[0].after_state["category_code"] == "payments"


def test_create_admin_hashes_password_and_does_not_overwrite_login(database):
    with Session(database) as db, db.begin():
        user = create_admin(db, " Admin ", "Администратор", "test-strong-password")
        db.flush()
        user_id = user.id
    with pytest.raises(ValueError, match="занят"), Session(database) as db, db.begin():
        create_admin(db, "admin", "Другое имя", "different-password")
    with Session(database) as db, db.begin():
        user = db.get(User, user_id)
        assert user.login == "admin"
        assert user.display_name == "Администратор"
        assert user.role is Role.ADMIN
        assert user.password_hash.startswith("$argon2id$")
        assert PasswordHasher().verify(user.password_hash, "test-strong-password")


def test_stale_ticket_update_cannot_overwrite_another_session(database, pg_engine):
    with database.begin():
        schema = database.scalar(text("SELECT current_schema()"))
        client = database.scalar(text(
            "INSERT INTO users (login, display_name, password_hash, role) "
            "VALUES ('client', 'Клиент', 'fixture', 'client') RETURNING id"
        ))
        ticket_id = database.scalar(text(
            "INSERT INTO tickets (client_id, text, impact, priority, queue_id, status) "
            "SELECT :client, 'Не открывается страница', 'partial', 'medium', id, 'needs_review' "
            "FROM support_queues WHERE code = 'manual_review' RETURNING tickets.id"
        ), {"client": client})

    with Session(database, expire_on_commit=False) as stale:
        with stale.begin():
            ticket = stale.get(Ticket, ticket_id)
        with pg_engine.begin() as connection:
            connection.execute(text(f"SET LOCAL search_path TO {schema}"))
            with Session(connection) as editor:
                editor.get(Ticket, ticket_id).priority = Priority.HIGH
                editor.flush()

        with pytest.raises(StaleDataError), stale.begin():
            ticket.priority = Priority.LOW

    with Session(database) as db:
        assert db.get(Ticket, ticket_id).priority is Priority.HIGH
