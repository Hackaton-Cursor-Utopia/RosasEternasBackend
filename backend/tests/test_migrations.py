"""Paso 1.3: la migración baseline (BORRADOR ER v1) sube limpio en una BD vacía.

D13: nunca SQLite para esto (FOR UPDATE, NUMERIC e índices únicos parciales no
se comportan igual). Se usa Postgres real; si no está disponible se omite con
un motivo claro.
"""

from __future__ import annotations

import os
import uuid
from pathlib import Path

import pytest
from flask import Flask
from flask_migrate import Migrate
from flask_migrate import upgrade as flask_migrate_upgrade
from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app.config import normalize_database_url

BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = BACKEND_DIR / "migrations"

EXPECTED_TABLES = {
    "alembic_version",
    "users",
    "products",
    "customers",
    "sales",
    "sale_items",
    "payments",
    "webhook_events",
    "alerts",
    "printable_qrs",
}


def _base_test_url() -> str:
    raw = os.environ.get(
        "TEST_DATABASE_URL",
        "postgresql+psycopg://rosas:rosas@localhost:5433/rosas_eternas_test",
    )
    return normalize_database_url(raw)


def test_migrations_upgrade_head():
    base_url = make_url(_base_test_url())
    admin_url = base_url.set(database="postgres")

    try:
        admin_engine = create_engine(admin_url, isolation_level="AUTOCOMMIT")
        with admin_engine.connect() as conn:
            conn.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres de pruebas no disponible para migraciones: {exc}")

    tmp_db_name = f"rosas_migracion_tmp_{uuid.uuid4().hex[:8]}"
    with admin_engine.connect() as conn:
        conn.execute(text(f'CREATE DATABASE "{tmp_db_name}"'))

    try:
        tmp_url = base_url.set(database=tmp_db_name)

        # App mínima y aislada de la app real: solo para que env.py de Alembic
        # (current_app.extensions['migrate'].db.engine) apunte a la BD vacía.
        migration_app = Flask(f"migration_check_{tmp_db_name}")
        # OJO: str(url) oculta el password ("***"); hay que pedirlo explícito.
        migration_app.config["SQLALCHEMY_DATABASE_URI"] = tmp_url.render_as_string(hide_password=False)
        migration_db = SQLAlchemy()
        migration_db.init_app(migration_app)
        migration_migrate = Migrate()
        migration_migrate.init_app(migration_app, migration_db, directory=str(MIGRATIONS_DIR))

        with migration_app.app_context():
            flask_migrate_upgrade(directory=str(MIGRATIONS_DIR), revision="head")

        check_engine = create_engine(tmp_url)
        with check_engine.connect() as conn:
            tables = set(
                conn.execute(
                    text("SELECT table_name FROM information_schema.tables WHERE table_schema = 'public'")
                ).scalars()
            )
        check_engine.dispose()

        assert EXPECTED_TABLES.issubset(tables)
    finally:
        with admin_engine.connect() as conn:
            conn.execute(text(f'DROP DATABASE IF EXISTS "{tmp_db_name}" WITH (FORCE)'))
        admin_engine.dispose()
