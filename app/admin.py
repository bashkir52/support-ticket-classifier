from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from psycopg.errors import UniqueViolation
from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from app.auth.api import create_account, require_roles
from app.db.models import (
    AuditEvent, Category, ClassificationStatus, Role, SupportQueue, Ticket, User, UserSession, add_event,
)
from app.db.session import Database
from app.schemas import (
    AccountView, AdminView, CategoryCreate, CategoryUpdate, CategoryView, CountRow,
    ThresholdInput, UserCreate, UserUpdate,
)
from app.tickets import MANUAL_QUEUE, get_settings, ticket_options


router = APIRouter(prefix="/api/admin", tags=["Администрирование"])
AdminUser = Annotated[User, Depends(require_roles(Role.ADMIN))]


def validate_work_queue(db: Session, queue_id: int) -> None:
    queue = db.get(SupportQueue, queue_id)
    if queue is None or queue.code == MANUAL_QUEUE:
        raise HTTPException(422, "Выберите рабочую очередь")


def flush_unique(db: Session, message: str) -> None:
    try:
        db.flush()
    except IntegrityError as error:
        if isinstance(error.orig, UniqueViolation):
            raise HTTPException(409, message) from None
        raise


@router.get("")
def dashboard(db: Database, _user: AdminUser) -> AdminView:
    def counts(column):
        return dict(db.execute(select(column, func.count()).group_by(column)).all())

    catalog = ticket_options(db)
    category_counts = counts(Ticket.category_id)
    status_counts = counts(Ticket.status)
    events = select(AuditEvent).options(joinedload(AuditEvent.actor)).order_by(AuditEvent.id.desc())
    return AdminView(
        confidence_threshold=get_settings(db).confidence_threshold,
        categories=catalog.categories,
        queues=[queue for queue in catalog.queues if queue.code != MANUAL_QUEUE],
        users=db.scalars(select(User).order_by(User.login)).all(),
        by_category=[
            CountRow(label=row.name, count=category_counts.get(row.id, 0)) for row in catalog.categories
        ] + [CountRow(label="Без категории", count=category_counts.get(None, 0))],
        by_status=[CountRow(label=status.value, count=status_counts.get(status, 0)) for status in ClassificationStatus],
        events=db.scalars(events).all(),
    )


@router.post("/categories", status_code=201, response_model=CategoryView)
def create_category(body: CategoryCreate, db: Database, user: AdminUser):
    validate_work_queue(db, body.queue_id)
    category = Category(**body.model_dump())
    db.add(category)
    flush_unique(db, "Категория с таким кодом или названием уже существует")
    add_event(db, user, "category_created", "category", category.id, f"Добавлена категория «{category.name}»")
    return category


@router.patch("/categories/{category_id}", status_code=204)
def update_category(category_id: int, body: CategoryUpdate, db: Database, user: AdminUser) -> None:
    category = db.get(Category, category_id, with_for_update=True)
    if category is None:
        raise HTTPException(404, "Категория не найдена")
    validate_work_queue(db, body.queue_id)
    before = {"name": category.name, "queue_id": category.queue_id, "is_active": category.is_active}
    after = body.model_dump()
    if before == after:
        return
    category.update(body.name, body.queue_id, body.is_active)
    flush_unique(db, "Категория с таким названием уже существует")
    add_event(db, user, "category_updated", "category", category.id,
              f"Изменена категория «{category.name}»", {"before": before, "after": after})


@router.patch("/settings", status_code=204)
def update_settings(body: ThresholdInput, db: Database, user: AdminUser) -> None:
    settings = get_settings(db, for_update=True)
    before = settings.confidence_threshold
    if before == body.confidence_threshold:
        return
    settings.update_threshold(body.confidence_threshold, user.id)
    add_event(db, user, "threshold_changed", "settings", settings.id,
              f"Порог уверенности изменён с {before:g} на {body.confidence_threshold:g}")


@router.post("/users", status_code=201, response_model=AccountView)
def create_user(body: UserCreate, db: Database, user: AdminUser):
    account = create_account(db, body)
    if account is None:
        raise HTTPException(409, "Этот логин уже занят")
    add_event(db, user, "user_created", "user", account.id, f"Создана учётная запись №{account.id}")
    return account


@router.patch("/users/{user_id}", status_code=204)
def update_user(user_id: int, body: UserUpdate, db: Database, user: AdminUser) -> None:
    # Обе строки блокируются по ID, чтобы встречные изменения шли по очереди.
    accounts = {row.id: row for row in db.scalars(
        select(User).where(User.id.in_((user.id, user_id))).order_by(User.id)
        .with_for_update().execution_options(populate_existing=True)
    )}
    if user.role != Role.ADMIN or user.is_blocked:
        raise HTTPException(403, "Недостаточно прав")
    if user_id == user.id and (body.is_blocked or body.role != Role.ADMIN):
        raise HTTPException(422, "Нельзя заблокировать себя или изменить свою роль")
    account = accounts.get(user_id)
    if account is None:
        raise HTTPException(404, "Учётная запись не найдена")
    before = {"role": account.role, "is_blocked": account.is_blocked}
    after = body.model_dump()
    if before == after:
        return
    account.update_access(body.role, body.is_blocked)
    if body.is_blocked:
        db.execute(update(UserSession).where(
            UserSession.user_id == account.id, UserSession.revoked_at.is_(None),
        ).values(revoked_at=func.now()))
    add_event(db, user, "user_updated", "user", account.id,
              f"Изменена учётная запись №{account.id}", {"before": before, "after": after})

