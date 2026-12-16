from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import SQLAlchemyError

from app.db.models import Base, Category, SupportQueue, SystemSettings
from app.db.session import open_engine


QUEUES = (
    ("account_support", "Поддержка аккаунтов"),
    ("payments_support", "Поддержка платежей"),
    ("technical_support", "Техническая поддержка"),
    ("manual_review", "Ручная проверка"),
)
CATEGORIES = (
    ("account", "Аккаунт", "account_support"),
    ("payments", "Платежи", "payments_support"),
    ("technical", "Техническая проблема", "technical_support"),
)


def initialize_database(connection):
    """Создать схему и начальные данные в транзакции вызывающего кода."""
    Base.metadata.create_all(connection)

    def add_missing(table, key, rows):
        statement = insert(table).on_conflict_do_nothing(index_elements=[key])
        connection.execute(statement, rows)

    add_missing(SupportQueue, SupportQueue.code, [
        {"code": code, "name": name} for code, name in QUEUES
    ])
    queue_ids = dict(connection.execute(select(SupportQueue.code, SupportQueue.id)).all())
    add_missing(Category, Category.code, [
        {"code": code, "name": name, "queue_id": queue_ids[queue]}
        for code, name, queue in CATEGORIES
    ])
    add_missing(SystemSettings, SystemSettings.id, [{"id": 1}])


if __name__ == "__main__":
    try:
        with open_engine() as engine, engine.begin() as connection:
            initialize_database(connection)
    except ValueError as error:
        raise SystemExit(str(error))
    except SQLAlchemyError:
        raise SystemExit("Не удалось подготовить БД. Проверьте подключение и права на создание таблиц.")
    print("Таблицы и начальные данные готовы.")
