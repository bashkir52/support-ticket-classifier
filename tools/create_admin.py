import argparse
import getpass
import warnings

from pydantic import ValidationError
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.auth.api import create_account
from app.db.models import Role, User
from app.db.session import open_engine
from app.schemas import UserCreate


def create_admin(db: Session, login: str, display_name: str, password: str) -> User:
    try:
        account = UserCreate(login=login, display_name=display_name, role=Role.ADMIN, password=password)
    except ValidationError as error:
        # Не печатаем исходные значения полей: среди них есть пароль.
        field = error.errors(include_input=False)[0]["loc"][0]
        raise ValueError(f"Недопустимое значение поля {field}") from None
    user = create_account(db, account)
    if user is None:
        raise ValueError("Этот логин уже занят")
    return user


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Создать администратора приложения")
    parser.add_argument("--login", default="admin")
    parser.add_argument("--name", default="Администратор")
    args = parser.parse_args()
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("error", getpass.GetPassWarning)
            password = getpass.getpass("Пароль администратора: ")
            if password != getpass.getpass("Повторите пароль: "):
                raise ValueError("Пароли не совпадают")
        with open_engine() as engine, Session(engine) as db, db.begin():
            login = create_admin(db, args.login, args.name, password).login
    except (EOFError, getpass.GetPassWarning):
        raise SystemExit("Для скрытого ввода пароля откройте PowerShell.")
    except ValueError as error:
        raise SystemExit(str(error))
    except SQLAlchemyError:
        raise SystemExit("Проверьте подключение к БД и запуск tools.init_db.")
    print(f"Администратор {login} создан.")
