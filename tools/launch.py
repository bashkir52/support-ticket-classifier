"""Подготовить локальную копию проекта и открыть её в браузере."""

import os
import secrets
import shutil
import socket
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path


LOCAL = Path(".local")
CLUSTER = LOCAL / "postgres"
DATA = CLUSTER / "data"
OWNER_KEY = CLUSTER / "launcher.key"
PORT_FILE = CLUSTER / "port.txt"
ENV = Path(".env")
ADMIN_FILE = LOCAL / "admin.txt"
HOST = "127.0.0.1"


def install_packages():
    # При повторном запуске достаточно сверить версии без обращения к сети.
    for line in Path("requirements.lock.txt").read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        package, expected = line.split(";")[0].split("==")
        try:
            if version(package.split("[")[0]) == expected:
                continue
        except PackageNotFoundError:
            pass
        print("Устанавливаю библиотеки. При первом запуске нужен интернет.")
        subprocess.run([sys.executable, "-m", "ensurepip"], check=True)
        subprocess.run([sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "--timeout", "60",
                        "-r", "requirements.lock.txt"], check=True)
        break


def postgres_bin():
    required = (DATA / "PG_VERSION").read_text().strip() if (DATA / "PG_VERSION").exists() else None
    root = Path(os.environ["ProgramFiles"]) / "PostgreSQL"
    folders = sorted((p for p in root.glob("*") if p.name.isdigit()),
                     key=lambda p: int(p.name), reverse=True)
    candidates = [p / "bin" for p in folders]
    if path := shutil.which("pg_ctl.exe"):
        candidates.append(Path(path).parent)
    for folder in candidates:
        if not all((folder / name).is_file() for name in ("initdb.exe", "pg_ctl.exe", "postgres.exe")):
            continue
        if required:
            info = subprocess.check_output([folder / "pg_ctl.exe", "--version"])
            if info.split()[-1].split(b".")[0].decode() != required:
                continue
        return folder
    raise SystemExit(f"Установите PostgreSQL {required or '18'} с сервером и утилитами командной строки. "
                     "При нестандартной установке добавьте папку bin в PATH.")


def free_port():
    with socket.socket() as sock:
        sock.bind((HOST, 0))
        return sock.getsockname()[1]


def start_postgres(folder):
    if not (DATA / "PG_VERSION").exists():
        print("Создаю локальную базу PostgreSQL...")
        if not OWNER_KEY.exists():
            OWNER_KEY.write_text(secrets.token_hex(24), encoding="ascii")
        subprocess.run([folder / "initdb.exe", "-D", DATA, "-U", "local_owner",
                        "--pwfile", OWNER_KEY, "-A", "scram-sha-256", "-E", "UTF8",
                        "--locale=C", "--no-instructions"], check=True)
    ctl = [folder / "pg_ctl.exe", "-D", DATA]
    if subprocess.run([*ctl, "status"], stdout=subprocess.DEVNULL).returncode == 0:
        return False
    if not PORT_FILE.exists() and OWNER_KEY.exists():
        PORT_FILE.write_text(str(free_port()), encoding="ascii")
    port = int(PORT_FILE.read_text().strip())
    subprocess.run([*ctl, "-l", CLUSTER / "server.log", "-o", f"-h {HOST} -p {port}",
                    "-w", "-t", "40", "start"], check=True)
    return True


def setup_database():
    import psycopg
    from psycopg import sql
    from sqlalchemy import select
    from sqlalchemy.orm import Session

    from app.db.models import User
    from app.db.session import open_engine
    from tools.create_admin import create_admin
    from tools.init_db import initialize_database

    port = int(PORT_FILE.read_text())
    if not ENV.exists():
        password = secrets.token_hex(24)
        ENV.write_text(f"DB_HOST={HOST}\nDB_PORT={port}\nDB_NAME=support_classifier\n"
                       f"DB_USER=support_app\nDB_PASSWORD={password}\nSESSION_COOKIE_SECURE=false\n",
                       encoding="utf-8")
    with open_engine() as engine:
        url = engine.url
        if (url.host, url.port, url.database, url.username) != (HOST, port, "support_classifier", "support_app"):
            raise SystemExit("Параметры подключения в .env отличаются от параметров локальной базы.")
        with psycopg.connect(host=HOST, port=port, user="local_owner", dbname="postgres",
                             password=OWNER_KEY.read_text().strip(), autocommit=True) as db:
            if not db.execute("SELECT 1 FROM pg_roles WHERE rolname='support_app'").fetchone():
                db.execute(sql.SQL("CREATE ROLE support_app LOGIN PASSWORD {}").format(sql.Literal(url.password)))
            if not db.execute("SELECT 1 FROM pg_database WHERE datname='support_classifier'").fetchone():
                db.execute("CREATE DATABASE support_classifier OWNER support_app")

        with engine.begin() as connection:
            initialize_database(connection)
        with Session(engine) as session, session.begin():
            if session.scalar(select(User.id).limit(1)) is None:
                password = secrets.token_urlsafe(15)
                create_admin(session, "admin", "Администратор", password)
                ADMIN_FILE.write_text(f"admin\n{password}\n", encoding="utf-8")
    if ADMIN_FILE.exists():
        print(r"Логин и пароль администратора сохранены в .local\admin.txt")


def launch():
    if sys.version_info < (3, 12) or sys.maxsize < 2**32:
        raise SystemExit("Для запуска установите Python 3.12 x64.")
    configured = ENV.exists() or bool(os.getenv("DB_PASSWORD"))
    local = not configured or OWNER_KEY.exists() or (DATA / "PG_VERSION").exists()
    folder = postgres_bin() if local else None
    install_packages()
    from psycopg import Error as PostgresError
    from sqlalchemy.exc import SQLAlchemyError

    started = False
    try:
        print("Подключаюсь к PostgreSQL...")
        if local:
            CLUSTER.mkdir(parents=True, exist_ok=True)
            started = start_postgres(folder)
        if OWNER_KEY.exists():
            setup_database()
        else:
            # У ранее настроенной установки уже есть своя БД и учётные записи.
            subprocess.run([sys.executable, "-m", "tools.check_db"], check=True)
        from tools.run_demo import main
        main()
    except (PostgresError, SQLAlchemyError):
        raise SystemExit(r"Не удалось подготовить базу. Проверьте .env и журнал .local\postgres\server.log.")
    finally:
        if started:
            subprocess.run([folder / "pg_ctl.exe", "-D", DATA, "-m", "fast", "-w", "stop"])


if __name__ == "__main__":
    import msvcrt

    LOCAL.mkdir(exist_ok=True)
    with (LOCAL / "launch.lock").open("a+b") as lock:
        try:
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            raise SystemExit("Программа уже запущена. Проверьте открытое окно запуска.")
        try:
            launch()
        except subprocess.CalledProcessError as error:
            raise SystemExit(f"Ошибка запуска {Path(error.cmd[0]).name}. Подробности выше.")
        except (OSError, ValueError) as error:
            raise SystemExit(str(error))
