import json
from datetime import UTC, datetime, timedelta
from hashlib import sha256

import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.db.models import Role, User, UserSession
from app.main import create_app
from tools.create_admin import create_admin

PASSWORD = "test-password-123"
AUTH = "/api/auth"
ADMIN_PROBE = "/api/admin"


@pytest.fixture
def client_factory(database, make_client):
    with Session(database) as db, db.begin():
        create_admin(db, "operator", "Оператор", PASSWORD)
    return make_client


@pytest.fixture
def client(client_factory):
    return client_factory()


def login(client, username="operator", password=PASSWORD):
    return client.post(f"{AUTH}/login", json={"login": username, "password": password})


def test_api_docs_use_browser_cookie_and_show_logout_header():
    paths = create_app().openapi()["paths"]
    for route, method in (("me", "get"), ("logout", "post")):
        parameters = paths[f"{AUTH}/{route}"][method].get("parameters", [])
        assert all(parameter["in"] != "cookie" for parameter in parameters)
    assert any(
        parameter["in"] == "header" and parameter["name"] == "X-CSRF-Token"
        for parameter in paths[f"{AUTH}/logout"]["post"]["parameters"]
    )


def test_login_saves_hashed_tokens_and_persists_across_app_instances(client, client_factory, database):
    response = login(client, username="  OPERATOR  ")
    assert response.status_code == 200
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    body = response.json()
    assert body["user"]["login"] == "operator"
    assert body["user"]["display_name"] == "Оператор"
    assert body["user"]["role"] == "admin"
    assert set(body["user"]) == {"id", "login", "display_name", "role"}
    assert response.headers["cache-control"] == "no-store"
    cookie = response.headers["set-cookie"]
    assert "HttpOnly" in cookie and "SameSite=lax" in cookie
    session_token = client.cookies["support_session"]
    assert session_token not in response.text

    with Session(database) as db:
        stored = db.scalars(select(UserSession)).one()
        assert stored.token_hash == sha256(session_token.encode()).hexdigest()
        assert stored.csrf_token_hash == sha256(body["csrf_token"].encode()).hexdigest()
        assert stored.expires_at - stored.created_at == timedelta(hours=8)

    restarted = client_factory()
    restarted.cookies.update(client.cookies)
    current = restarted.get(f"{AUTH}/me")
    assert current.status_code == 200
    assert current.headers["content-type"] == "application/json; charset=utf-8"
    assert current.json() == body
    assert current.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("username,password", [
    ("operator", "wrong-password"), ("missing", PASSWORD), ("bad\0login", PASSWORD),
])
def test_rejected_login_does_not_create_session(client, database, username, password):
    response = login(client, username, password)
    assert response.status_code == 401
    assert response.headers["content-type"] == "application/json; charset=utf-8"
    assert "set-cookie" not in response.headers
    with Session(database) as db:
        assert db.scalar(select(func.count()).select_from(UserSession)) == 0


def test_rejects_cross_origin_login_without_json_content_type(client):
    response = client.post(
        f"{AUTH}/login",
        content=json.dumps({"login": "operator", "password": PASSWORD}).encode(),
        headers={"Origin": "https://other.example"},
    )
    assert response.status_code == 422
    assert "set-cookie" not in response.headers
    assert PASSWORD not in response.text


def test_validation_error_does_not_echo_password(client):
    password = "secret" * 24
    response = login(client, password=password)
    assert response.status_code == 422
    assert password not in response.text


def test_blocking_rejects_existing_session_and_new_login(client, database):
    assert login(client).status_code == 200
    with Session(database) as db, db.begin():
        db.execute(update(User).values(is_blocked=True))

    assert client.get(f"{AUTH}/me").status_code == 401
    assert login(client).status_code == 401
    with Session(database) as db:
        assert db.scalar(select(func.count()).select_from(UserSession)) == 1


def test_role_change_takes_effect_on_next_request(client, database):
    assert client.get(ADMIN_PROBE).status_code == 401
    assert login(client).status_code == 200
    assert client.get(ADMIN_PROBE).status_code == 200
    with Session(database) as db, db.begin():
        db.execute(update(User).values(role=Role.SUPPORT))

    assert client.get(f"{AUTH}/me").json()["user"]["role"] == "support"
    assert client.get(ADMIN_PROBE).status_code == 403


def test_expired_session_is_rejected(client, database):
    assert login(client).status_code == 200
    now = datetime.now(UTC)
    with Session(database) as db, db.begin():
        db.execute(update(UserSession).values(
            created_at=now - timedelta(hours=9), expires_at=now - timedelta(hours=1)
        ))
    assert client.get(f"{AUTH}/me").status_code == 401


def test_logout_requires_csrf_and_revokes_session(client, client_factory, database):
    csrf_token = login(client).json()["csrf_token"]
    session_token = client.cookies["support_session"]
    assert client.post(f"{AUTH}/logout").status_code == 403

    other = client_factory()
    other_csrf = login(other).json()["csrf_token"]
    assert client.post(f"{AUTH}/logout", headers={"X-CSRF-Token": other_csrf}).status_code == 403
    assert client.get(f"{AUTH}/me").status_code == 200

    response = client.post(f"{AUTH}/logout", headers={"X-CSRF-Token": csrf_token})
    assert response.status_code == 204
    assert "support_session" not in client.cookies
    client.cookies.set("support_session", session_token)
    assert client.get(f"{AUTH}/me").status_code == 401
    assert other.get(f"{AUTH}/me").status_code == 200

    with Session(database) as db:
        stored = db.scalars(select(UserSession).where(
            UserSession.token_hash == sha256(session_token.encode()).hexdigest()
        )).one()
        assert stored.revoked_at is not None


def test_secure_cookie_can_be_enabled(client_factory, monkeypatch):
    monkeypatch.setenv("SESSION_COOKIE_SECURE", "true")
    client = client_factory()
    assert "Secure" in login(client).headers["set-cookie"]
