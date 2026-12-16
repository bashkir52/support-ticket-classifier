from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import PositiveInt
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from app.auth.api import require_roles
from app.db.models import (
    AuditKind, Category, ClassificationResult, ClassificationStatus, HistoryAction, Impact,
    Priority, Role, RoutingReason, SupportQueue, SystemSettings, Ticket, TicketChangeError,
    TicketHistory, User, add_event,
)
from app.db.session import Database
from app.schemas import PriorityInput, ReviewInput, StaffTicket, TicketDetail, TicketInput, TicketOptions, TicketRow


router = APIRouter(prefix="/api/tickets", tags=["Обращения"])
MANUAL_QUEUE = "manual_review"
PRIORITY_BY_IMPACT = {
    Impact.NONE: Priority.LOW,
    Impact.PARTIAL: Priority.MEDIUM,
    Impact.BLOCKED: Priority.HIGH,
}
HISTORY_MESSAGES = {
    HistoryAction.REGISTERED: "Обращение зарегистрировано",
    HistoryAction.CONFIRMED: "Категория подтверждена",
    HistoryAction.CORRECTED: "Категория исправлена",
    HistoryAction.PRIORITY_CHANGED: "Приоритет изменён",
}

ClientUser = Annotated[User, Depends(require_roles(Role.CLIENT))]
StaffUser = Annotated[User, Depends(require_roles(Role.SUPPORT))]
TicketReader = Annotated[User, Depends(require_roles(Role.CLIENT, Role.SUPPORT))]


def get_settings(db: Session, for_update=False) -> SystemSettings:
    settings = db.get(SystemSettings, 1, with_for_update=for_update)
    if settings is None:
        raise HTTPException(503, "Настройки системы недоступны")
    return settings


def save_ticket(db: Session, ticket: Ticket, entry: TicketHistory) -> Ticket:
    """Сохранить обращение, его историю и журнал одной транзакцией."""
    user, action = entry.actor, entry.action
    db.add(ticket)
    db.flush()  # Получаем номер и версию до записи в журнал.
    message = f"{HISTORY_MESSAGES[action]} · №{ticket.id}"
    add_event(db, user, f"ticket_{action.value}", "ticket", ticket.id, message)
    if action == HistoryAction.REGISTERED and ticket.prediction.routing_reason == RoutingReason.MODEL_ERROR:
        add_event(db, user, "model_error", "ticket", ticket.id,
                  f"Модель не выдала прогноз · №{ticket.id}", kind=AuditKind.ERROR)

    return ticket


def classify(db: Session, classifier, text: str, threshold: float) -> ClassificationResult:
    """Определить причину выбора очереди, даже если модель недоступна."""
    prediction = ClassificationResult(threshold_used=threshold, routing_reason=RoutingReason.MODEL_ERROR)
    if classifier is None:
        return prediction
    try:
        code, confidence = classifier.predict(text)
        if not code or len(code) > 50 or "\0" in code or not 0 <= confidence <= 1:
            return prediction
    except Exception:
        return prediction

    category = db.scalar(select(Category).where(Category.code == code).with_for_update(read=True))
    prediction.record_prediction(code, confidence, category)
    return prediction


@router.post("", status_code=201, response_model=TicketDetail)
def submit_ticket(body: TicketInput, request: Request, db: Database, user: ClientUser):
    threshold = get_settings(db).confidence_threshold
    prediction = classify(db, request.app.state.classifier, body.text, threshold)
    ticket = Ticket(client_id=user.id, text=body.text, impact=body.impact,
                    priority=PRIORITY_BY_IMPACT[body.impact], prediction=prediction)
    if prediction.routing_reason == RoutingReason.AUTOMATIC:
        ticket.category = prediction.predicted_category
        ticket.queue = ticket.category.queue
        ticket.status = ClassificationStatus.AUTO
    else:
        ticket.queue = db.scalar(select(SupportQueue).where(SupportQueue.code == MANUAL_QUEUE))
        if ticket.queue is None:
            raise HTTPException(503, "Очередь ручной проверки недоступна")
        ticket.status = ClassificationStatus.NEEDS_REVIEW
    entry = ticket.add_record(user, HistoryAction.REGISTERED)
    return save_ticket(db, ticket, entry)


@router.get("", response_model=list[TicketRow])
def list_tickets(
    db: Database, user: TicketReader,
    number: PositiveInt | None = None,
    category_id: PositiveInt | None = None,
    queue_id: PositiveInt | None = None,
    priority: Priority | None = None,
    status: ClassificationStatus | None = None,
):
    query = select(Ticket).options(joinedload(Ticket.category), joinedload(Ticket.queue))
    if user.role == Role.CLIENT:
        query = query.where(Ticket.client_id == user.id)
    else:
        filters = {Ticket.id: number, Ticket.category_id: category_id, Ticket.queue_id: queue_id,
                   Ticket.priority: priority, Ticket.status: status}
        for column, value in filters.items():
            if value is not None:
                query = query.where(column == value)
    return db.scalars(query.order_by(Ticket.id.desc())).all()


@router.get("/options", dependencies=[Depends(require_roles(Role.SUPPORT))])
def ticket_options(db: Database) -> TicketOptions:
    return TicketOptions(
        categories=db.scalars(select(Category).order_by(Category.name)).all(),
        queues=db.scalars(select(SupportQueue).order_by(SupportQueue.id)).all(),
    )


def get_ticket(db: Session, ticket_id: int, user: User, version: int | None = None) -> Ticket:
    # При правке блокируем строку до записи истории и сверяем версию из формы.
    ticket = db.get(Ticket, ticket_id, with_for_update=version is not None)
    if ticket is None or (user.role == Role.CLIENT and ticket.client_id != user.id):
        raise HTTPException(404, "Обращение не найдено")
    if version is not None and ticket.version != version:
        raise HTTPException(409, "Обращение уже изменилось. Откройте карточку заново.")
    return ticket


@router.get("/{ticket_id}")
def ticket_detail(ticket_id: int, db: Database, user: TicketReader) -> StaffTicket | TicketDetail:
    ticket = get_ticket(db, ticket_id, user)
    view = StaffTicket if user.role == Role.SUPPORT else TicketDetail
    return view.model_validate(ticket)


@router.post("/{ticket_id}/review", response_model=StaffTicket)
def review_ticket(ticket_id: int, body: ReviewInput, db: Database, user: StaffUser):
    ticket = get_ticket(db, ticket_id, user, body.version)
    category = db.get(Category, body.category_id, with_for_update={"read": True})
    if category is None:
        raise HTTPException(422, "Выберите активную категорию")
    try:
        entry = ticket.review(category, user, body.reason)
    except TicketChangeError as error:
        raise HTTPException(422, str(error)) from None
    return save_ticket(db, ticket, entry)


@router.post("/{ticket_id}/priority", response_model=StaffTicket)
def change_priority(ticket_id: int, body: PriorityInput, db: Database, user: StaffUser):
    ticket = get_ticket(db, ticket_id, user, body.version)
    try:
        entry = ticket.change_priority(body.priority, user, body.reason)
    except TicketChangeError as error:
        raise HTTPException(422, str(error)) from None
    return save_ticket(db, ticket, entry)
