"""La migración inicial produce el mismo esquema que DataBase/schema_v2.2.sql y
los modelos SQLAlchemy coinciden con ella (Postgres real, nunca SQLite)."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from flask_migrate import downgrade as flask_migrate_downgrade
from flask_migrate import upgrade as flask_migrate_upgrade
from sqlalchemy import create_engine, text
from sqlalchemy.engine import make_url

from app import create_app
from app.config import TestConfig
from app.extensions import db

BACKEND_DIR = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = BACKEND_DIR / "migrations"
MIGRATION_SQL = MIGRATIONS_DIR / "sql" / "0001_schema_v2_3.sql"
SOURCE_SQL = BACKEND_DIR.parent / "DataBase" / "schema_v2.2.sql"
SEED_SQL = BACKEND_DIR.parent / "DataBase" / "seed.sql"

EXPECTED_TABLES = {
    "sujetos", "usuarios", "sucursales", "empleados", "configuracionnegocio", "catalogomaestro",
    "catalogodescriptivo", "productos", "productoatributos", "qrimprimibles", "pedidos",
    "detallepedido", "detallepersonalizacion", "detalleextras", "dedicatorias", "envios", "pagos",
    "webhookeventos", "alertas", "idempotenciaclaves",
}
EXPECTED_VIEWS = {"vw_saldos_clientes", "vw_contabilidad_pagos"}

# Todo lo que define el esquema, leído del catálogo de Postgres.
SCHEMA_QUERIES = {
    "columns": """
        SELECT table_name, column_name, data_type, character_maximum_length, numeric_precision,
               numeric_scale, is_nullable, column_default, is_identity, identity_start,
               identity_minimum, identity_maximum
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name <> 'alembic_version'""",
    "constraints": """
        SELECT c.conrelid::regclass::text, c.conname, pg_get_constraintdef(c.oid)
        FROM pg_constraint c JOIN pg_namespace n ON n.oid = c.connamespace
        WHERE n.nspname = 'public' AND c.conrelid::regclass::text <> 'alembic_version'""",
    "indexes": """
        SELECT tablename, indexname, indexdef FROM pg_indexes
        WHERE schemaname = 'public' AND tablename <> 'alembic_version'""",
    "triggers": "SELECT tgname, pg_get_triggerdef(oid) FROM pg_trigger WHERE NOT tgisinternal",
    "views": "SELECT viewname, definition FROM pg_views WHERE schemaname = 'public'",
    "functions": """
        SELECT p.proname, pg_get_functiondef(p.oid)
        FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'public'""",
}


@pytest.fixture()
def temp_database():
    """Crea bases vacías temporales y las borra al terminar."""
    base = make_url(TestConfig.SQLALCHEMY_DATABASE_URI)
    admin = create_engine(base.set(database="postgres"), isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(text("SELECT 1"))
    except Exception as exc:  # noqa: BLE001
        pytest.skip(f"Postgres de pruebas no disponible: {exc}")
    created: list[str] = []

    def _create() -> str:
        name = f"rosas_migracion_tmp_{uuid.uuid4().hex[:8]}"
        with admin.connect() as connection:
            connection.execute(text(f'CREATE DATABASE "{name}"'))
        created.append(name)
        return base.set(database=name).render_as_string(hide_password=False)

    yield _create
    for name in created:
        with admin.connect() as connection:
            connection.execute(text(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)'))
    admin.dispose()


def _app_for(url: str):
    class Temp(TestConfig):
        SQLALCHEMY_DATABASE_URI = url

    app = create_app("test")
    app.config.from_object(Temp)
    # Flask-SQLAlchemy ya creó el engine con la URL anterior: se vuelve a registrar.
    app.extensions.pop("sqlalchemy")
    db.init_app(app)
    return app


def _snapshot(url: str) -> dict:
    engine = create_engine(url)
    with engine.connect() as connection:
        result = {
            name: sorted(tuple(str(v) for v in row) for row in connection.execute(text(query)))
            for name, query in SCHEMA_QUERIES.items()
        }
    engine.dispose()
    return result


def _apply_file(url: str, path: Path) -> None:
    engine = create_engine(url)
    raw = engine.raw_connection()
    try:
        with raw.cursor() as cursor:
            cursor.execute(path.read_text(encoding="utf-8"))
        raw.commit()
    finally:
        raw.close()
        engine.dispose()


def test_upgrade_downgrade_upgrade(temp_database):
    url = temp_database()
    app = _app_for(url)
    with app.app_context():
        flask_migrate_upgrade(directory=str(MIGRATIONS_DIR))
    first = _snapshot(url)
    assert {row[0] for row in first["columns"]} == EXPECTED_TABLES | EXPECTED_VIEWS
    assert {row[0] for row in first["views"]} == EXPECTED_VIEWS
    assert len(first["triggers"]) == 4

    with app.app_context():
        flask_migrate_downgrade(directory=str(MIGRATIONS_DIR), revision="base")
    assert all(not rows for rows in _snapshot(url).values())

    with app.app_context():
        flask_migrate_upgrade(directory=str(MIGRATIONS_DIR))
        db.engine.dispose()
    assert _snapshot(url) == first


@pytest.mark.skipif(not SOURCE_SQL.exists(), reason="DataBase/ no está junto a Backend/")
def test_migraciones_igual_a_schema_v22(temp_database):
    # La 0001 es el esquema v2.3 (no se edita); la tabla de la v2.4 entra por la 0002.
    assert MIGRATION_SQL.read_bytes() != b""
    assert "idempotenciaclaves" in SOURCE_SQL.read_text(encoding="utf-8")
    migrated, direct = temp_database(), temp_database()
    app = _app_for(migrated)
    with app.app_context():
        flask_migrate_upgrade(directory=str(MIGRATIONS_DIR))
        db.engine.dispose()
    _apply_file(direct, SOURCE_SQL)
    left, right = _snapshot(migrated), _snapshot(direct)
    for section in SCHEMA_QUERIES:
        assert left[section] == right[section], section


def test_modelos_coinciden_con_la_base(temp_database):
    url = temp_database()
    app = _app_for(url)
    with app.app_context():
        flask_migrate_upgrade(directory=str(MIGRATIONS_DIR))
        with db.engine.connect() as connection:
            differences = compare_metadata(MigrationContext.configure(connection), db.metadata)
        db.engine.dispose()
    assert differences == []


@pytest.mark.skipif(not SEED_SQL.exists(), reason="DataBase/seed.sql no está disponible")
def test_seed_de_base_funciona_con_el_backend(temp_database):
    url = temp_database()
    app = _app_for(url)
    with app.app_context():
        flask_migrate_upgrade(directory=str(MIGRATIONS_DIR))
        db.engine.dispose()
    _apply_file(url, SEED_SQL)
    with app.app_context():
        from app.services import catalog, customers, settings

        assert str(settings.shipping_cost()) == "120.00"
        assert customers.walk_in_id() is not None
        assert sorted(catalog.tariff_tiers()) == [(1, 30), (12, 25)]
        assert catalog.find_item(catalog.EXTRAS, "perlas") is not None
        db.session.remove()
        db.engine.dispose()
    body = app.test_client().get("/api/catalogos").get_json()
    assert {"ColoresRosas", "Listones", "Papeles", "Extras", "Ocasiones", "Colecciones"} <= set(body)
    with app.app_context():
        db.engine.dispose()
