import os
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated

from dotenv import load_dotenv
from fastapi import Depends, Request
from sqlalchemy import create_engine
from sqlalchemy.engine import URL
from sqlalchemy.orm import Session


def _environment():
    load_dotenv(Path(__file__).resolve().parents[2] / ".env", interpolate=False)
    return os.environ


def database_url(settings=None) -> URL:
    """Собрать адрес PostgreSQL с учётом специальных символов в пароле."""
    if settings is None:
        settings = _environment()
    password = settings.get("DB_PASSWORD")
    if not password:
        raise ValueError("Укажите DB_PASSWORD в .env или переменных окружения")
    try:
        port = int(settings.get("DB_PORT", "5432"))
        if not 1 <= port <= 65535:
            raise ValueError
    except ValueError:
        raise ValueError("DB_PORT должен быть целым числом от 1 до 65535") from None
    return URL.create(
        "postgresql+psycopg", username=settings.get("DB_USER", "support_app"), password=password,
        host=settings.get("DB_HOST", "127.0.0.1"), port=port,
        database=settings.get("DB_NAME", "support_classifier"),
    )


def session_cookie_secure() -> bool:
    value = _environment().get("SESSION_COOKIE_SECURE", "false").strip().lower()
    if value not in {"true", "false"}:
        raise ValueError("SESSION_COOKIE_SECURE должен быть true или false")
    return value == "true"


@contextmanager
def open_engine():
    engine = create_engine(
        database_url(), pool_pre_ping=True, hide_parameters=True, connect_args={"connect_timeout": 5},
    )
    try:
        yield engine
    finally:
        engine.dispose()


def get_db(request: Request):
    with Session(request.app.state.engine) as db, db.begin():
        yield db


# Завершаем транзакцию до отправки ответа. При ошибке db.begin() откатывает изменения.
Database = Annotated[Session, Depends(get_db, scope="function")]
