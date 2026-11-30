"""Descuento y regreso de stock con FOR UPDATE ordenado por id (3.3).

Solo participan los renglones `desdeinventario`. `cantidadapartada` guarda lo
que de verdad se descontó, que es lo único que se regresa al cancelar.
"""

from __future__ import annotations

from sqlalchemy import select

from ..extensions import db
from ..models import DetallePedido, Producto


def _lines(order) -> list[DetallePedido]:
    return list(
        db.session.scalars(
            select(DetallePedido)
            .where(
                DetallePedido.ridpedido == order.ridpedido,
                DetallePedido.desdeinventario.is_(True),
                DetallePedido.ridproducto.isnot(None),
            )
            .order_by(DetallePedido.riddetalle)
        ).all()
    )


def _locked_products(lines: list[DetallePedido]) -> dict[int, Producto]:
    ids = sorted({line.ridproducto for line in lines})
    if not ids:
        return {}
    db.session.flush()
    rows = db.session.scalars(
        select(Producto)
        .where(Producto.ridproducto.in_(ids))
        .order_by(Producto.ridproducto)
        .with_for_update()
        .execution_options(populate_existing=True)
    ).all()
    return {product.ridproducto: product for product in rows}


def commit_stock(order) -> list[str]:
    """Descuenta lo que haya (nunca baja de 0). Devuelve los faltantes."""
    lines = _lines(order)
    products = _locked_products(lines)
    shortages: list[str] = []
    for line in lines:
        product = products.get(line.ridproducto)
        if product is None:
            continue
        take = min(product.stock, line.cantidad - line.cantidadapartada)
        product.stock -= take
        line.cantidadapartada += take
        missing = line.cantidad - line.cantidadapartada
        if missing:
            shortages.append(f"{line.nombreproducto} (faltan {missing})")
    return shortages


def release_stock(order) -> None:
    lines = [line for line in _lines(order) if line.cantidadapartada]
    products = _locked_products(lines)
    for line in lines:
        product = products.get(line.ridproducto)
        if product is not None:
            product.stock += line.cantidadapartada
            line.cantidadapartada = 0
