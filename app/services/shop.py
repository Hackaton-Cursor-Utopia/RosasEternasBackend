"""Tienda pública (D11): reusa pedidos y pagos con canal TiendaWeb."""

from __future__ import annotations

from flask import current_app
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from ..errors import AppError
from ..extensions import db
from ..models import Pedido, Producto
from ..money import quantize2
from ..timeutil import utcnow
from . import push_attempts, settings
from .charges import create_charge
from .ledger import lock_order, order_payments, recompute_order
from .pricing import PricingError, split_deposit
from .sales import create_sale, full_load, hash_token


def catalog_products(q: str | None = None, seasonal: bool | None = None) -> list[Producto]:
    from .customers import like_pattern

    query = select(Producto).options(joinedload(Producto.ocasion)).where(Producto.activo.is_(True), Producto.stock > 0)
    if q:
        query = query.where(Producto.nombreramo.ilike(like_pattern(q), escape="\\"))
    if seasonal is not None:
        query = query.where(Producto.estemporada.is_(seasonal))
    return list(db.session.scalars(query.order_by(Producto.nombreramo, Producto.ridproducto)).all())


def catalog_product(product_id: int) -> Producto | None:
    """Un ramo visible en la tienda (mismas reglas que el catálogo), o None."""
    return db.session.scalar(
        select(Producto)
        .options(joinedload(Producto.ocasion))
        .where(Producto.ridproducto == product_id, Producto.activo.is_(True), Producto.stock > 0)
    )


def catalog_products_by_ids(ids: list[int]) -> list[Producto]:
    """Los ramos visibles de `ids`, en el mismo orden (los no disponibles se omiten)."""
    if not ids:
        return []
    rows = db.session.scalars(
        select(Producto)
        .options(joinedload(Producto.ocasion))
        .where(Producto.ridproducto.in_(ids), Producto.activo.is_(True), Producto.stock > 0)
    ).all()
    by_id = {p.ridproducto: p for p in rows}
    return [by_id[i] for i in ids if i in by_id]


def check_plan(plan: str) -> None:
    if plan == "deposit" and not current_app.config["SHOP_ALLOW_DEPOSIT"]:
        raise AppError(
            "La tienda en línea solo acepta el pago completo.",
            details={"fields": {"payment_plan": "full"}},
        )


def check_privacy(accepted: bool) -> None:
    """La tienda pide datos personales: sin aceptar el aviso de privacidad no se crea el pedido."""
    if accepted is not True:
        raise AppError(
            "Para continuar debes aceptar el aviso de privacidad.",
            details={"fields": {"acepta_privacidad": "Debes aceptar el aviso de privacidad."}},
        )


def create_shop_order(data, *, folio: str | None = None):
    """`data` es un SaleCreateIn ya armado por el blueprint (sin precios del cliente)."""
    check_plan(data.payment_plan)
    result = create_sale(
        data, channel="TiendaWeb", origin="Web", overwrite_customer=False, folio=folio
    )
    if result.duplicate:
        # Sin sesión no se entregan datos de un pedido existente.
        raise push_attempts.too_many(60)
    return result


def order_by_token(token: str) -> Pedido:
    order = None
    if 10 <= len(token) <= 100:
        order = db.session.scalar(
            select(Pedido).where(Pedido.tokenseguimiento == hash_token(token)).options(*full_load())
        )
    if order is None:
        raise AppError("Pedido no encontrado.", code="NOT_FOUND")
    return order


def active_charge(payments) -> object | None:
    """Cobro CoDi pendiente y todavía vigente."""
    now = utcnow()
    for payment in reversed(list(payments)):
        if payment.estado == "Pendiente" and payment.es_codi and (payment.venceen is None or payment.venceen > now):
            return payment
    return None


def next_amount(order: Pedido):
    """Cuánto toca cobrar ahora: el anticipo si no se ha pagado nada, o el saldo."""
    if order.modalidadpago == "Anticipo" and order.montopagado <= 0:
        first = next((p for p in order.pagos if p.tipopago == "Anticipo"), None)
        if first is not None:
            return first.monto
        try:
            return split_deposit(order.total, percent=settings.deposit_percent())
        except PricingError:  # total tan chico que no admite anticipo
            return order.total
    return quantize2(order.total - order.montopagado)


def retry_payment(token: str, method: str):
    order_id = order_by_token(token).ridpedido
    try:
        order = lock_order(order_id)
        recompute_order(order)
        payments = order_payments(order)
        if order.estadopedido == "Cancelado" or order.saldo <= 0:
            raise AppError("Este pedido ya no admite pagos.", code="SALE_NOT_PAYABLE")
        if active_charge(payments) is not None:
            raise AppError("Ya hay un cobro vigente para este pedido.", code="INVALID_TRANSITION")
        payment = create_charge(order, method=method, amount=next_amount(order))
        recompute_order(order)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return order, payment
