import os
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.main import create_app


@pytest.fixture(scope="session")
def pg_engine():
    raw = os.environ.get("TEST_DATABASE_URL")
    if not raw:
        pytest.skip("Укажите TEST_DATABASE_URL для отдельной тестовой БД PostgreSQL")
    url = make_url(raw)
    if url.drivername != "postgresql+psycopg" or url.database != "support_classifier_test":
        pytest.fail("TEST_DATABASE_URL должен указывать на support_classifier_test через psycopg")
    engine = create_engine(url, hide_parameters=True)
    try:
        with engine.begin() as connection:
            if connection.scalar(text("SELECT current_database()")) != "support_classifier_test":
                pytest.fail("Подключение ведёт не в тестовую БД")
            if connection.scalar(text(
                "SELECT rolsuper FROM pg_roles WHERE rolname = current_user"
            )):
                pytest.fail("Тесты должны работать от отдельной роли без прав суперпользователя")
        yield engine
    finally:
        engine.dispose()


@pytest.fixture()
def database(pg_engine):
    from app.db.models import Base
    from tools.init_db import initialize_database

    # Каждая проверка получает свои таблицы в собственной схеме.
    schema = "test_" + uuid4().hex
    with pg_engine.connect() as connection:
        with connection.begin():
            connection.execute(text(f"CREATE SCHEMA {schema}"))
            connection.execute(text(f"SET search_path TO {schema}"))
        try:
            with connection.begin():
                initialize_database(connection)
            yield connection
        finally:
            connection.rollback()
            with connection.begin():
                Base.metadata.drop_all(connection)
                connection.execute(text("RESET search_path"))
                connection.execute(text(f"DROP SCHEMA {schema}"))


@pytest.fixture
def make_client(database, request):
    def create(app=None):
        if app is None:
            app = create_app()
        app.state.engine = database
        client = TestClient(app, base_url="https://testserver")
        request.addfinalizer(client.close)
        return client

    return create
