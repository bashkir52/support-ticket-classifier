from __future__ import annotations

from datetime import datetime
from enum import StrEnum

from sqlalchemy import (
    CheckConstraint, DateTime, Enum as SqlEnum,
    ForeignKey, String, Text, func,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship

# StrEnum даёт строковые значения в нижнем регистре, например Role.CLIENT == "client".
Role = StrEnum("Role", "CLIENT SUPPORT ADMIN")
Impact = StrEnum("Impact", "NONE PARTIAL BLOCKED")
Priority = StrEnum("Priority", "LOW MEDIUM HIGH")
ClassificationStatus = StrEnum("ClassificationStatus", "AUTO NEEDS_REVIEW REVIEWED")
RoutingReason = StrEnum("RoutingReason", "AUTOMATIC LOW_CONFIDENCE INACTIVE_CATEGORY UNKNOWN_CATEGORY MODEL_ERROR")
HistoryAction = StrEnum("HistoryAction", "REGISTERED CONFIRMED CORRECTED PRIORITY_CHANGED")
AuditKind = StrEnum("AuditKind", "ACTION ERROR")


def enum_type(enum_class, name):
    # В таблицах храним значения перечислений, например "client".
    return SqlEnum(enum_class, name=name, native_enum=False, create_constraint=True,
                   validate_strings=True, values_callable=lambda cls: [item.value for item in cls])


class Base(DeclarativeBase):
    id: Mapped[int] = mapped_column(primary_key=True, sort_order=-1)


class CreatedAt:
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())


class User(CreatedAt, Base):
    __tablename__ = "users"

    login: Mapped[str] = mapped_column(String(100), unique=True)
    display_name: Mapped[str] = mapped_column(String(150))
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[Role] = mapped_column(enum_type(Role, "user_role"))
    is_blocked: Mapped[bool] = mapped_column(server_default="false")

    def update_access(self, role: Role, is_blocked: bool) -> None:
        self.role = role
        self.is_blocked = is_blocked


class UserSession(CreatedAt, Base):
    __tablename__ = "sessions"
    __table_args__ = (CheckConstraint("expires_at > created_at", name="ck_session_expiry"),)

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    token_hash: Mapped[str] = mapped_column(String(64), unique=True)
    csrf_token_hash: Mapped[str] = mapped_column(String(64))
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    user: Mapped[User] = relationship()


class SupportQueue(Base):
    __tablename__ = "support_queues"

    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(150), unique=True)


class Category(Base):
    __tablename__ = "categories"

    code: Mapped[str] = mapped_column(String(50), unique=True)
    name: Mapped[str] = mapped_column(String(150), unique=True)
    is_active: Mapped[bool] = mapped_column(server_default="true")
    queue_id: Mapped[int] = mapped_column(ForeignKey("support_queues.id"), index=True)

    queue: Mapped[SupportQueue] = relationship()

    def update(self, name: str, queue_id: int, is_active: bool) -> None:
        self.name = name
        self.queue_id = queue_id
        self.is_active = is_active


class TicketChangeError(ValueError):
    """Пользователь не может применить изменение к текущей версии обращения."""


class Ticket(CreatedAt, Base):
    __tablename__ = "tickets"
    __table_args__ = (
        CheckConstraint("char_length(text) BETWEEN 10 AND 5000", name="ck_ticket_length"),
        CheckConstraint("version >= 1", name="ck_ticket_version"),
        CheckConstraint("status = 'needs_review' OR category_id IS NOT NULL",
                        name="ck_ticket_assigned_category"),
    )

    client_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    text: Mapped[str] = mapped_column(Text)
    impact: Mapped[Impact] = mapped_column(enum_type(Impact, "ticket_impact"))
    priority: Mapped[Priority] = mapped_column(enum_type(Priority, "ticket_priority"), index=True)
    category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"), index=True)
    queue_id: Mapped[int] = mapped_column(ForeignKey("support_queues.id"), index=True)
    status: Mapped[ClassificationStatus] = mapped_column(
        enum_type(ClassificationStatus, "ticket_status"), index=True
    )
    version: Mapped[int] = mapped_column(server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    client: Mapped[User] = relationship()
    category: Mapped[Category | None] = relationship()
    queue: Mapped[SupportQueue] = relationship()
    prediction: Mapped[ClassificationResult | None] = relationship()
    history: Mapped[list[TicketHistory]] = relationship(order_by="TicketHistory.id")

    __mapper_args__ = {"version_id_col": version}

    def snapshot(self) -> dict:
        """Сохраняем названия на момент действия, даже если справочники изменятся."""
        category = self.category
        return {
            "category_id": category.id if category else None,
            "category_code": category.code if category else None,
            "category_name": category.name if category else None,
            "queue_id": self.queue.id, "queue_name": self.queue.name,
            "priority": self.priority, "status": self.status,
        }

    def add_record(self, actor: User, action: HistoryAction, before: dict | None = None,
                   reason: str | None = None) -> TicketHistory:
        entry = TicketHistory(actor=actor, action=action, reason=reason or None,
                              before_state=before, after_state=self.snapshot())
        self.history.append(entry)
        return entry

    def review(self, category: Category, actor: User, reason: str) -> TicketHistory:
        """Уточнить категорию и очередь, сохранив исходный прогноз."""
        if not category.is_active:
            raise TicketChangeError("Выберите активную категорию")
        same_category = self.category_id == category.id and self.queue_id == category.queue_id
        if self.status == ClassificationStatus.REVIEWED and same_category:
            raise TicketChangeError("Эта категория уже подтверждена")
        prediction = self.prediction
        confirmed = (prediction is not None and prediction.predicted_category_id == category.id
                     and self.category_id in (None, category.id))
        if not confirmed and not reason:
            raise TicketChangeError("Укажите причину выбора категории")
        before = self.snapshot()
        self.queue = category.queue
        self.category = category
        self.status = ClassificationStatus.REVIEWED
        action = HistoryAction.CONFIRMED if confirmed else HistoryAction.CORRECTED
        return self.add_record(actor, action, before, reason)

    def change_priority(self, priority: Priority, actor: User, reason: str) -> TicketHistory:
        if not reason:
            raise TicketChangeError("Укажите причину изменения приоритета")
        if self.priority == priority:
            raise TicketChangeError("Выберите другой приоритет")
        before = self.snapshot()
        self.priority = priority
        return self.add_record(actor, HistoryAction.PRIORITY_CHANGED, before, reason)


class ClassificationResult(CreatedAt, Base):
    __tablename__ = "classification_results"
    __table_args__ = (
        CheckConstraint("confidence IS NULL OR confidence BETWEEN 0 AND 1",
                        name="ck_prediction_confidence"),
        CheckConstraint("threshold_used BETWEEN 0 AND 1", name="ck_prediction_threshold"),
        CheckConstraint(
            "(routing_reason = 'model_error' AND confidence IS NULL "
            "AND predicted_code IS NULL) OR "
            "(routing_reason <> 'model_error' AND confidence IS NOT NULL "
            "AND predicted_code IS NOT NULL)",
            name="ck_prediction_outcome",
        ),
    )

    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), unique=True)
    predicted_category_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id"))
    predicted_code: Mapped[str | None] = mapped_column(String(50))
    predicted_name: Mapped[str | None] = mapped_column(String(150))
    confidence: Mapped[float | None]
    threshold_used: Mapped[float]
    model_version: Mapped[str | None] = mapped_column(String(100))
    routing_reason: Mapped[RoutingReason] = mapped_column(
        enum_type(RoutingReason, "prediction_routing_reason")
    )

    predicted_category: Mapped[Category | None] = relationship()

    def record_prediction(self, code: str, confidence: float, category: Category | None) -> None:
        self.predicted_category = category
        self.predicted_code = code
        self.predicted_name = category.name if category else None
        self.confidence = confidence
        if category is None:
            self.routing_reason = RoutingReason.UNKNOWN_CATEGORY
        elif not category.is_active:
            self.routing_reason = RoutingReason.INACTIVE_CATEGORY
        elif confidence < self.threshold_used:
            self.routing_reason = RoutingReason.LOW_CONFIDENCE
        else:
            self.routing_reason = RoutingReason.AUTOMATIC


class TicketHistory(CreatedAt, Base):
    __tablename__ = "ticket_history"
    __table_args__ = (
        CheckConstraint("action = 'registered' OR actor_id IS NOT NULL", name="ck_history_manual_actor"),
        CheckConstraint(
            "action NOT IN ('corrected', 'priority_changed') OR "
            "(reason IS NOT NULL AND char_length(btrim(reason)) > 0)",
            name="ck_history_reason",
        ),
    )

    ticket_id: Mapped[int] = mapped_column(ForeignKey("tickets.id"), index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[HistoryAction] = mapped_column(enum_type(HistoryAction, "history_action"))
    reason: Mapped[str | None] = mapped_column(Text)
    before_state: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))
    after_state: Mapped[dict] = mapped_column(JSONB(none_as_null=True))

    actor: Mapped[User | None] = relationship()


class SystemSettings(Base):
    __tablename__ = "settings"
    __table_args__ = (
        CheckConstraint("id = 1", name="ck_settings_singleton"),
        CheckConstraint("confidence_threshold BETWEEN 0 AND 1", name="ck_settings_threshold"),
    )

    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    confidence_threshold: Mapped[float] = mapped_column(server_default="0.65")
    updated_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    def update_threshold(self, value: float, actor_id: int) -> None:
        self.confidence_threshold = value
        self.updated_by_id = actor_id


class AuditEvent(CreatedAt, Base):
    __tablename__ = "audit_events"

    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    kind: Mapped[AuditKind] = mapped_column(enum_type(AuditKind, "audit_kind"), index=True)
    event_code: Mapped[str] = mapped_column(String(80))
    entity_type: Mapped[str | None] = mapped_column(String(50))
    entity_id: Mapped[str | None] = mapped_column(String(100))
    message: Mapped[str] = mapped_column(Text)
    details: Mapped[dict | None] = mapped_column(JSONB(none_as_null=True))

    actor: Mapped[User | None] = relationship()


def add_event(db, user: User, code: str, entity: str, entity_id: int, message: str,
              details=None, kind=AuditKind.ACTION):
    db.add(AuditEvent(
        actor_id=user.id, kind=kind, event_code=code, entity_type=entity,
        entity_id=str(entity_id), message=message, details=details,
    ))
