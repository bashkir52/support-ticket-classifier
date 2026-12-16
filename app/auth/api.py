import hmac
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from secrets import token_urlsafe

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session, contains_eager

from app.db.models import Role, User, UserSession
from app.db.session import Database
from app.schemas import LoginRequest, SessionView, UserCreate

router = APIRouter(prefix="/api/auth", tags=["Авторизация"])
SESSION_COOKIE = "support_session"
SESSION_LIFETIME = timedelta(hours=8)
hasher = PasswordHasher()
DUMMY_HASH = hasher.hash(token_urlsafe(32))


def create_account(db: Session, account: UserCreate) -> User | None:
    statement = insert(User).values(
        login=account.login, display_name=account.display_name, role=account.role,
        password_hash=hasher.hash(account.password.get_secret_value()),
    )
    return db.scalar(statement.on_conflict_do_nothing(index_elements=[User.login]).returning(User))


def _token_hash(token: str) -> str:
    return sha256(token.encode()).hexdigest()


def csrf_token_for(session_token: str) -> str:
    """Восстановить тот же CSRF-токен после обновления страницы."""
    return hmac.digest(session_token.encode(), b"support-session-csrf-v1", "sha256").hex()


class AuthService:
    def __init__(self, db: Session):
        self.db = db

    def authenticate(self, login: str, password: str) -> tuple[SessionView, str] | None:
        login = login.strip().casefold()
        if not 1 <= len(login) <= 100 or "\0" in login:
            return None

        # Блокировка учётной записи и выдача нового сеанса не должны пересекаться.
        user = self.db.scalar(select(User).where(User.login == login).with_for_update(read=True))
        # Проверяем хеш даже для неизвестного логина.
        try:
            hasher.verify(user.password_hash if user else DUMMY_HASH, password)
        except (InvalidHashError, VerificationError):
            return None
        if user is None or user.is_blocked:
            return None

        token = token_urlsafe(32)
        csrf = csrf_token_for(token)
        now = datetime.now(UTC)
        self.db.add(UserSession(
            user_id=user.id, token_hash=_token_hash(token),
            csrf_token_hash=_token_hash(csrf),
            created_at=now, expires_at=now + SESSION_LIFETIME,
        ))
        return SessionView(user=user, csrf_token=csrf), token

    def resolve(self, session_token: str | None) -> UserSession | None:
        if not session_token:
            return None
        query = select(UserSession).join(UserSession.user).options(contains_eager(UserSession.user))
        return self.db.scalar(query.where(
            UserSession.token_hash == _token_hash(session_token),
            UserSession.revoked_at.is_(None), UserSession.expires_at > datetime.now(UTC),
            User.is_blocked.is_(False),
        ))


def get_session(request: Request, db: Database,
                csrf_token: str | None = Header(None, alias="X-CSRF-Token")) -> UserSession:
    session = AuthService(db).resolve(request.cookies.get(SESSION_COOKIE))
    if session is None:
        raise HTTPException(401, "Требуется вход в систему")
    if request.method not in {"GET", "HEAD", "OPTIONS"}:
        if not csrf_token or not hmac.compare_digest(session.csrf_token_hash, _token_hash(csrf_token)):
            raise HTTPException(403, "Отсутствует или неверен CSRF-токен")
    return session


def require_roles(*roles: Role):
    def check_role(session: UserSession = Depends(get_session)):
        if session.user.role not in roles:
            raise HTTPException(403, "Недостаточно прав")
        return session.user

    return check_role


@router.post("/login")
def login(body: LoginRequest, request: Request, response: Response, db: Database) -> SessionView:
    session = AuthService(db).authenticate(body.login, body.password.get_secret_value())
    if session is None:
        raise HTTPException(401, "Неверный логин или пароль")
    view, token = session
    response.set_cookie(
        SESSION_COOKIE, token, max_age=int(SESSION_LIFETIME.total_seconds()),
        path="/api", secure=request.app.state.secure_cookie, httponly=True,
    )
    return view


@router.get("/me")
def me(request: Request, session: UserSession = Depends(get_session)) -> SessionView:
    return SessionView(user=session.user, csrf_token=csrf_token_for(request.cookies[SESSION_COOKIE]))


@router.post("/logout", status_code=204)
def logout(request: Request, response: Response, session: UserSession = Depends(get_session)) -> None:
    session.revoked_at = datetime.now(UTC)
    response.delete_cookie(SESSION_COOKIE, path="/api", secure=request.app.state.secure_cookie, httponly=True)
