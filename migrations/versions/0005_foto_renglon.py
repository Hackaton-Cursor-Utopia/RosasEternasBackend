"""detallepedido.imagenurl: foto opcional del ramo en una venta express.

Revision ID: 0005_foto_renglon
Revises: 0004_ocasiones_productos
Create Date: 2026-12-14
"""

from alembic import op

revision = "0005_foto_renglon"
down_revision = "0004_ocasiones_productos"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute("ALTER TABLE detallepedido ADD COLUMN IF NOT EXISTS imagenurl VARCHAR(500)")


def downgrade() -> None:
    op.execute("ALTER TABLE detallepedido DROP COLUMN IF EXISTS imagenurl")
