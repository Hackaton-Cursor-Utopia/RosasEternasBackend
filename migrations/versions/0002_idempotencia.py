"""Claves de idempotencia (BE-003, esquema v2.4).

Agrega solo la tabla `idempotenciaclaves`; su SQL es copia de
DataBase/migraciones/v2.3_a_v2.4.sql. No se edita la 0001.

Revision ID: 0002_idempotencia
Revises: 0001_v2_3
Create Date: 2026-12-03
"""

from pathlib import Path

from alembic import context, op

revision = "0002_idempotencia"
down_revision = "0001_v2_3"
branch_labels = None
depends_on = None

SQL = Path(__file__).resolve().parent.parent / "sql" / "0002_idempotencia.sql"


def upgrade() -> None:
    sql = SQL.read_text(encoding="utf-8")
    if context.is_offline_mode():
        op.execute(sql)
        return
    with op.get_bind().connection.dbapi_connection.cursor() as cursor:
        cursor.execute(sql)


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS idempotenciaclaves")
