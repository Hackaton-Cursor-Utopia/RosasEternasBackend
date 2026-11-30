"""Esquema inicial v2.3 (copia exacta de DataBase/schema_v2.2.sql).

El modelo de datos manda desde DataBase/: esta migración ejecuta una copia
literal de su SQL (CHECKs, identities con rango, triggers, índices y las dos
vistas), no un autogenerado desde los modelos. La prueba
tests/test_migrations.py compara el resultado con DataBase/schema_v2.2.sql
cuando esa carpeta está disponible.

Reemplaza al borrador v1 (revisión fadbb84c40bc), que nunca se aplicó en
Render. Una base local con ese borrador se recrea (ver docs/API.md).

Revision ID: 0001_v2_3
Revises:
Create Date: 2026-11-30
"""

from pathlib import Path

from alembic import context, op

revision = "0001_v2_3"
down_revision = None
branch_labels = None
depends_on = None

SCHEMA_SQL = Path(__file__).resolve().parent.parent / "sql" / "0001_schema_v2_3.sql"

# Las vistas primero: vw_saldos_clientes depende de configuracionnegocio.
_VIEWS = ("vw_contabilidad_pagos", "vw_saldos_clientes")
# En orden inverso a las llaves foráneas.
_TABLES = (
    "alertas",
    "webhookeventos",
    "pagos",
    "envios",
    "dedicatorias",
    "detalleextras",
    "detallepersonalizacion",
    "detallepedido",
    "pedidos",
    "qrimprimibles",
    "productoatributos",
    "productos",
    "catalogodescriptivo",
    "catalogomaestro",
    "configuracionnegocio",
    "empleados",
    "sucursales",
    "usuarios",
    "sujetos",
)


def upgrade() -> None:
    sql = SCHEMA_SQL.read_text(encoding="utf-8")
    if context.is_offline_mode():
        op.execute(sql)
        return
    # Cursor del driver, sin parámetros: admite varias sentencias, "::" y "%".
    with op.get_bind().connection.dbapi_connection.cursor() as cursor:
        cursor.execute(sql)


def downgrade() -> None:
    for view in _VIEWS:
        op.execute(f"DROP VIEW IF EXISTS {view}")
    for table in _TABLES:
        op.execute(f"DROP TABLE IF EXISTS {table}")
    op.execute("DROP FUNCTION IF EXISTS fn_set_actualizadoen()")
