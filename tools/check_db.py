from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.db.session import open_engine


if __name__ == "__main__":
    try:
        with open_engine() as engine, engine.connect() as connection:
            name = connection.scalar(text("SELECT current_database()"))
            print(f"Подключение работает. База: {name}")
    except ValueError as error:
        raise SystemExit(str(error))
    except SQLAlchemyError:
        raise SystemExit("Проверьте запуск PostgreSQL и настройки .env.")
