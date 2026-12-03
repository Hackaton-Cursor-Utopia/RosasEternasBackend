"""pedidos.entregainmediata (BE-004, esquema v2.4).

Revision ID: 0003_entrega_inmediata
Revises: 0002_idempotencia
Create Date: 2026-12-03
"""

from pathlib import Path

from alembic import context, op

revision = "0003_entrega_inmediata"
down_revision = "0002_idempotencia"
branch_labels = None
depends_on = None

SQL = Path(__file__).resolve().parent.parent / "sql" / "0003_entrega_inmediata.sql"


def upgrade() -> None:
    sql = SQL.read_text(encoding="utf-8")
    if context.is_offline_mode():
        op.execute(sql)
        return
    with op.get_bind().connection.dbapi_connection.cursor() as cursor:
        cursor.execute(sql)


def downgrade() -> None:
    op.execute("ALTER TABLE pedidos DROP COLUMN IF EXISTS entregainmediata")
