"""Ocasión de los productos del seed (la tienda filtra por ocasión).

Migración de DATOS: asigna la ocasión solo a los productos del seed cuyo
ridocasion sea NULL (no pisa lo que ya se editó) y solo si la opción existe en el
catálogo 'Ocasiones'. Si falta la opción o el producto, no hace nada.

Revision ID: 0004_ocasiones_productos
Revises: 0003_entrega_inmediata
Create Date: 2026-12-11
"""

from alembic import op

revision = "0004_ocasiones_productos"
down_revision = "0003_entrega_inmediata"
branch_labels = None
depends_on = None

OCASIONES = {
    "san-valentin": ("DE-001", "DE-005", "DE-007"),
    "aniversarios": ("DE-002", "DE-003", "DE-006"),
    "cumpleanos": ("DE-004", "DE-008", "DE-009"),
}


def upgrade() -> None:
    for clave, skus in OCASIONES.items():
        lista = ", ".join(f"'{sku}'" for sku in skus)
        op.execute(
            f"""
            UPDATE productos p
            SET ridocasion = d.riddescriptivo
            FROM catalogodescriptivo d
            JOIN catalogomaestro m ON m.ridcatalogo = d.ridcatalogo
            WHERE m.nombrecatalogo = 'Ocasiones' AND d.clave = '{clave}'
              AND p.sku IN ({lista}) AND p.ridocasion IS NULL
            """
        )


def downgrade() -> None:
    # Es dato, no esquema: no se desasigna nada (no se sabe si Miguel lo editó después).
    pass
