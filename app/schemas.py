"""Данные форм и ответы API для трёх ролей."""

from datetime import datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, PositiveInt, SecretStr, StringConstraints, field_validator

from app.db.models import AuditKind, ClassificationStatus, HistoryAction, Impact, Priority, Role, RoutingReason


Name = Annotated[str, StringConstraints(
    strip_whitespace=True, min_length=1, max_length=150, pattern=r"^[^\x00]+$",
)]


class LoginRequest(BaseModel):
    login: str = Field(min_length=1, max_length=256)
    password: SecretStr = Field(min_length=1, max_length=128)


class UserCreate(BaseModel):
    login: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=1, max_length=100, pattern=r"^[^\x00]+$",
    )]
    display_name: Name
    password: SecretStr = Field(min_length=12, max_length=128)
    role: Role

    @field_validator("login", mode="before")
    @classmethod
    def normalize_login(cls, login):
        return login.casefold() if isinstance(login, str) else login


class CategoryCreate(BaseModel):
    code: Annotated[str, StringConstraints(strip_whitespace=True, pattern=r"^[a-z][a-z0-9_-]{0,49}$")]
    name: Name
    queue_id: PositiveInt


class CategoryUpdate(BaseModel):
    name: Name
    queue_id: PositiveInt
    is_active: bool


class ThresholdInput(BaseModel):
    confidence_threshold: float = Field(ge=0, le=1)


class UserUpdate(BaseModel):
    role: Role
    is_blocked: bool


Reason = Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000, pattern=r"^[^\x00]*$")]


class TicketInput(BaseModel):
    text: Annotated[str, StringConstraints(
        strip_whitespace=True, min_length=10, max_length=5000, pattern=r"^[^\x00]*$",
    )]
    impact: Impact


class ReviewInput(BaseModel):
    category_id: PositiveInt
    version: PositiveInt
    reason: Reason = ""


class PriorityInput(BaseModel):
    priority: Priority
    version: PositiveInt
    reason: Reason


class RecordView(BaseModel):
    model_config = ConfigDict(from_attributes=True)


class ActorView(RecordView):
    login: str
    display_name: str


class UserView(ActorView):
    id: int
    role: Role


class SessionView(BaseModel):
    user: UserView
    csrf_token: str


class NamedItem(RecordView):
    id: int
    code: str
    name: str


class CategoryView(NamedItem):
    is_active: bool
    queue_id: int


class TicketOptions(BaseModel):
    categories: list[CategoryView]
    queues: list[NamedItem]


class TicketRow(RecordView):
    id: int
    category: NamedItem | None
    queue: NamedItem
    priority: Priority
    status: ClassificationStatus
    created_at: datetime


class TicketDetail(TicketRow):
    text: str
    impact: Impact
    version: int


class PredictionView(RecordView):
    predicted_category_id: int | None
    predicted_code: str | None
    predicted_name: str | None
    confidence: float | None
    threshold_used: float
    routing_reason: RoutingReason


class HistoryView(RecordView):
    actor: ActorView | None
    action: HistoryAction
    reason: str | None
    before_state: dict | None
    after_state: dict
    created_at: datetime


class StaffTicket(TicketDetail):
    prediction: PredictionView | None
    history: list[HistoryView]


class AccountView(UserView):
    is_blocked: bool


class EventView(RecordView):
    actor: ActorView | None
    event_code: str
    kind: AuditKind
    message: str
    created_at: datetime


class CountRow(BaseModel):
    label: str
    count: int


class AdminView(TicketOptions):
    confidence_threshold: float
    users: list[AccountView]
    by_category: list[CountRow]
    by_status: list[CountRow]
    events: list[EventView]
