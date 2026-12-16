import pytest

from app.db import session as config
from app.db.session import database_url


def test_connection_keeps_password_with_url_delimiters():
    url = database_url({
        "DB_HOST": "localhost",
        "DB_PORT": "5433",
        "DB_NAME": "support_classifier",
        "DB_USER": "support_app",
        "DB_PASSWORD": "test@:/#?",
    })

    assert url.drivername == "postgresql+psycopg"
    assert url.port == 5433
    assert url.database == "support_classifier"
    assert url.password == "test@:/#?"
    assert "test@:/#?" not in str(url)


def test_connection_requires_password():
    with pytest.raises(ValueError, match="DB_PASSWORD"):
        database_url({})


def test_dotenv_keeps_dollar_expression_in_password(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "__file__", str(tmp_path / "app" / "db" / "session.py"))
    monkeypatch.setenv("COURSE_PASSWORD_SUFFIX", "different")
    monkeypatch.delenv("DB_PASSWORD", raising=False)
    (tmp_path / ".env").write_text(
        "DB_PASSWORD='prefix${COURSE_PASSWORD_SUFFIX}suffix'\n", encoding="utf-8"
    )
    assert config.database_url().password == "prefix${COURSE_PASSWORD_SUFFIX}suffix"
