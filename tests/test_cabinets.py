from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from types import SimpleNamespace

import pytest
from fastapi import Header, Request
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from app.auth.api import get_session
from app.db.models import AuditEvent, Category, Role, User
from app.db.session import Database, get_db
from app.main import create_app
from tools.create_admin import create_admin


PASSWORD = "course-test-password"
MESSAGE = "После оплаты подписка не появилась."


@pytest.fixture
def cabinet(database, make_client):
    with Session(database) as db, db.begin():
        for login, role in (
            ("admin", Role.ADMIN), ("worker", Role.SUPPORT),
            ("client", Role.CLIENT), ("other", Role.CLIENT),
        ):
            create_admin(db, login, login, PASSWORD).role = role

    app = create_app()
    app.state.classifier = SimpleNamespace(predict=lambda text: ("payments", 0.65))

    def login(name, application=app):
        client = make_client(application)
        response = client.post("/api/auth/login", json={"login": name, "password": PASSWORD})
        assert response.status_code == 200
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
        return client

    return app, login


def submit(client, text=MESSAGE, impact="partial"):
    return client.post("/api/tickets", json={"text": text, "impact": impact})


def test_home_serves_login_page(monkeypatch):
    monkeypatch.setenv("DB_PASSWORD", "unused-test-password")
    with TestClient(create_app()) as client:
        response = client.get("/")
        assert response.status_code == 200
        assert 'id="login-form"' in response.text
        assert client.get("/static/app.js").status_code == 200


@pytest.mark.parametrize("length,expected", [
    (0, 422), (9, 422), (10, 201), (11, 201),
    (100, 201), (4999, 201), (5000, 201), (5001, 422),
])
def test_submission_checks_trimmed_text_length(cabinet, length, expected):
    _, login = cabinet
    client = login("client")
    response = submit(client, "  " + "т" * length + "  ")
    assert response.status_code == expected
    tickets = client.get("/api/tickets")
    assert tickets.status_code == 200
    if expected == 201:
        assert response.json()["text"] == "т" * length
        assert [row["id"] for row in tickets.json()] == [response.json()["id"]]
    else:
        assert tickets.json() == []


@pytest.mark.parametrize("impact,priority", [
    ("none", "low"), ("partial", "medium"), ("blocked", "high"), ("other", None),
])
def test_submission_impact_classes(cabinet, impact, priority):
    _, login = cabinet
    client = login("client")
    response = submit(client, impact=impact)
    if priority is None:
        assert response.status_code == 422
        assert client.get("/api/tickets").json() == []
    else:
        assert response.status_code == 201
        assert response.json()["priority"] == priority


@pytest.mark.parametrize("confidence,queue", [
    (0.649, "manual_review"), (0.650, "payments_support"), (0.651, "payments_support"),
])
def test_routing_at_confidence_threshold(cabinet, confidence, queue):
    app, login = cabinet
    app.state.classifier = SimpleNamespace(predict=lambda text: ("payments", confidence))
    response = submit(login("client"))
    assert response.status_code == 201
    assert response.json()["queue"]["code"] == queue


def test_client_sees_only_own_ticket_after_app_restart(cabinet):
    _, login = cabinet
    client = login("client")
    no_csrf = client.headers.pop("X-CSRF-Token")
    assert submit(client).status_code == 403
    client.headers["X-CSRF-Token"] = no_csrf
    response = submit(client, f"  {MESSAGE}  ", "blocked")
    assert response.status_code == 201
    ticket = response.json()
    ticket_id = ticket["id"]
    assert ticket["text"] == MESSAGE
    assert ticket["status"] == "auto"
    assert ticket["priority"] == "high"
    assert ticket["category"]["code"] == "payments"
    assert ticket["queue"]["code"] == "payments_support"
    other = login("other")
    assert other.get("/api/tickets").json() == []
    assert other.get(f"/api/tickets/{ticket_id}").status_code == 404

    after_restart = login("client", create_app())
    assert [row["id"] for row in after_restart.get("/api/tickets").json()] == [ticket_id]
    detail = after_restart.get(f"/api/tickets/{ticket_id}").json()
    assert detail == ticket
    assert "prediction" not in detail and "history" not in detail


@pytest.mark.parametrize("code,confidence,reason", [
    ("payments", 0.649, "low_confidence"),
    ("unrecognized", 0.99, "unknown_category"),
    ("payments", 0.99, "inactive_category"),
    (None, None, "model_error"),
    (None, None, "missing_model"),
])
def test_manual_routing_keeps_original_prediction_and_audits_model_failure(
    cabinet, database, code, confidence, reason,
):
    app, login = cabinet
    if reason == "inactive_category":
        with Session(database) as db, db.begin():
            db.scalar(select(Category).where(Category.code == code)).is_active = False
    if reason == "model_error":
        def predict(_):
            raise RuntimeError("private model exception detail")
        app.state.classifier = SimpleNamespace(predict=predict)
    elif reason == "missing_model":
        app.state.classifier = None
        reason = "model_error"
    else:
        app.state.classifier = SimpleNamespace(predict=lambda text: (code, confidence))

    response = submit(login("client"), impact="none")
    assert response.status_code == 201
    ticket = response.json()
    assert ticket["priority"] == "low"
    assert ticket["status"] == "needs_review"
    assert ticket["category"] is None
    assert ticket["queue"]["code"] == "manual_review"

    detail = login("worker").get(f'/api/tickets/{ticket["id"]}').json()
    assert detail["prediction"]["predicted_code"] == code
    assert detail["prediction"]["confidence"] == confidence
    assert detail["prediction"]["threshold_used"] == 0.65
    assert detail["prediction"]["routing_reason"] == reason
    assert detail["history"][0]["action"] == "registered"
    with Session(database) as db:
        events = list(db.scalars(select(AuditEvent).order_by(AuditEvent.id)))
        assert events[0].event_code == "ticket_registered"
        if reason == "model_error":
            assert len(events) == 2
            assert events[1].event_code == "model_error"
            assert events[1].kind == "error"
            assert "private model exception detail" not in events[1].message


def test_worker_filters_and_preserves_original_prediction_on_review(cabinet):
    app, login = cabinet
    app.state.classifier = SimpleNamespace(predict=lambda text: ("payments", 0.6))
    customer = login("client")
    ticket_id = submit(customer).json()["id"]
    path = f"/api/tickets/{ticket_id}"
    worker = login("worker")
    options = worker.get("/api/tickets/options").json()
    account = next(row for row in options["categories"] if row["code"] == "account")
    manual = next(row for row in options["queues"] if row["code"] == "manual_review")
    payments = next(row for row in options["categories"] if row["code"] == "payments")
    matching = dict(number=ticket_id, priority="medium", status="needs_review", queue_id=manual["id"])
    assert [row["id"] for row in worker.get("/api/tickets", params=matching).json()] == [ticket_id]
    assert worker.get("/api/tickets", params={**matching, "category_id": payments["id"]}).json() == []
    assert worker.get("/api/tickets", params={**matching, "number": ticket_id + 1}).json() == []

    review = {"category_id": account["id"], "version": 1}
    assert customer.post(f"{path}/review", json=review).status_code == 403
    assert worker.post(f"{path}/review", json=review).status_code == 422
    response = worker.post(f"{path}/review", json={**review, "reason": "Проблема со входом"})
    assert response.status_code == 200
    reviewed = response.json()
    assert reviewed["status"] == "reviewed"
    assert reviewed["queue"]["code"] == "account_support"
    assert reviewed["prediction"]["predicted_name"] == "Платежи"
    change = {"priority": "high", "version": 1, "reason": "Работа остановлена"}
    assert worker.post(f"{path}/priority", json=change).status_code == 409
    change["version"] = reviewed["version"]
    assert worker.post(f"{path}/priority", json={**change, "reason": "  "}).status_code == 422
    response = worker.post(f"{path}/priority", json=change)
    assert response.status_code == 200
    history = response.json()["history"]
    assert [event["action"] for event in history] == ["registered", "corrected", "priority_changed"]
    assert history[1]["actor"]["login"] == "worker"
    assert history[1]["after_state"]["category_code"] == "account"
    assert history[2]["before_state"]["priority"] == "medium"
    assert history[2]["after_state"]["priority"] == "high"


def test_worker_can_confirm_the_active_prediction_without_a_reason(cabinet):
    _, login = cabinet
    ticket = submit(login("client")).json()
    response = login("worker").post(
        f'/api/tickets/{ticket["id"]}/review',
        json={"category_id": ticket["category"]["id"], "version": ticket["version"]},
    )
    assert response.status_code == 200
    assert response.json()["history"][-1]["action"] == "confirmed"


def test_failed_changes_leave_ticket_and_history_unchanged(cabinet):
    _, login = cabinet
    ticket = submit(login("client")).json()
    worker = login("worker")
    path = f'/api/tickets/{ticket["id"]}'
    review = {"category_id": ticket["category"]["id"], "version": ticket["version"]}
    confirmed = worker.post(f"{path}/review", json=review)
    assert confirmed.status_code == 200
    detail = confirmed.json()
    version = detail["version"]
    repeated = worker.post(f"{path}/review", json={**review, "version": version})
    assert repeated.status_code == 422
    assert repeated.json()["detail"] == "Эта категория уже подтверждена"
    unchanged = worker.post(f"{path}/priority", json={
        "version": version, "priority": detail["priority"], "reason": "Повторная проверка",
    })
    assert unchanged.status_code == 422
    assert unchanged.json()["detail"] == "Выберите другой приоритет"
    assert worker.get(path).json() == detail


def test_admin_manages_catalog_threshold_and_reports(cabinet):
    _, login = cabinet
    admin = login("admin")
    client = login("client")
    assert client.get("/api/admin").status_code == 403
    ticket = submit(client).json()
    assert admin.patch("/api/admin/settings", json={"confidence_threshold": 1.01}).status_code == 422
    assert admin.patch("/api/admin/settings", json={"confidence_threshold": 0.8}).status_code == 204
    assert submit(client).json()["status"] == "needs_review"

    data = admin.get("/api/admin").json()
    queue_id = next(row["id"] for row in data["queues"] if row["code"] == "technical_support")
    category = {"code": "other", "name": "Прочее", "queue_id": queue_id}
    created = admin.post("/api/admin/categories", json=category)
    assert created.status_code == 201
    assert admin.post("/api/admin/categories", json=category).status_code == 409
    category_path = f'/api/admin/categories/{created.json()["id"]}'
    assert admin.patch(category_path, json={
        "name": "Другие вопросы", "queue_id": queue_id, "is_active": False,
    }).status_code == 204
    result = admin.get("/api/admin").json()
    assert result["confidence_threshold"] == 0.8
    assert {row["label"]: row["count"] for row in result["by_status"]} == {
        "auto": 1, "needs_review": 1, "reviewed": 0,
    }
    assert {row["label"]: row["count"] for row in result["by_category"]}["Платежи"] == 1
    renamed = next(row for row in result["categories"] if row["code"] == "other")
    assert renamed["name"] == "Другие вопросы" and not renamed["is_active"]
    assert ticket["status"] == "auto"
    assert {"ticket_registered", "threshold_changed", "category_created", "category_updated"} <= {
        row["event_code"] for row in result["events"]
    }


def test_admin_creates_changes_and_blocks_account_without_exposing_password(cabinet, database):
    _, login = cabinet
    admin = login("admin")
    response = admin.post("/api/admin/users", json={
        "login": "  NEW  ", "display_name": "Новый пользователь",
        "password": PASSWORD, "role": "client",
    })
    assert response.status_code == 201
    path = f'/api/admin/users/{response.json()["id"]}'
    account = login("new")
    assert admin.patch(path, json={"role": "support", "is_blocked": False}).status_code == 204
    assert account.get("/api/auth/me").json()["user"]["role"] == "support"
    assert admin.patch(path, json={"role": "support", "is_blocked": True}).status_code == 204
    assert account.get("/api/auth/me").status_code == 401
    assert account.post("/api/auth/login", json={"login": "new", "password": PASSWORD}).status_code == 401
    assert admin.patch(path, json={"role": "support", "is_blocked": False}).status_code == 204
    assert account.get("/api/auth/me").status_code == 401
    assert login("new").get("/api/auth/me").status_code == 200
    report = admin.get("/api/admin")
    assert PASSWORD not in report.text and "password_hash" not in report.text
    with Session(database) as db:
        assert db.scalar(select(User).where(User.login == "new")).password_hash.startswith("$argon2")


def test_two_admins_cannot_block_each_other_at_the_same_time(cabinet, database):
    app, login = cabinet
    with Session(database) as db, db.begin():
        create_admin(db, "second_admin", "Второй администратор", PASSWORD)
    first = login("admin")
    second = login("second_admin")
    first_id = first.get("/api/auth/me").json()["user"]["id"]
    second_id = second.get("/api/auth/me").json()["user"]["id"]
    schema = database.scalar(text("SELECT current_schema()"))
    barrier = Barrier(2, timeout=10)

    def get_independent_db():
        with Session(database.engine) as db, db.begin():
            db.execute(text(f"SET LOCAL search_path TO {schema}"))
            yield db

    def authorize_at_same_time(request: Request, db: Database, token: str = Header(alias="X-CSRF-Token")):
        session = get_session(request, db, token)
        barrier.wait()
        return session

    def block(client, target_id):
        return client.patch(f"/api/admin/users/{target_id}", json={"role": "admin", "is_blocked": True})

    app.dependency_overrides[get_db] = get_independent_db
    app.dependency_overrides[get_session] = authorize_at_same_time
    with ThreadPoolExecutor(max_workers=2) as executor:
        responses = [executor.submit(block, first, second_id), executor.submit(block, second, first_id)]
        assert sorted(response.result().status_code for response in responses) == [204, 403]
