"""Fuente única de montopagado, saldo y estadopago (D4).

Se recalculan SIEMPRE desde `pagos`, con la fila del pedido bloqueada y en la
misma transacción que cambia un pago. Nunca se incrementan a mano.
Orden de candados: pedido -> pagos -> productos (por id).
"""

from __future__ import annotations

import re

from sqlalchemy import select

from ..extensions import db
from ..models import Pago, Pedido
from ..money import ZERO, quantize2
from ..timeutil import utcnow
from .stock import commit_stock


def lock_order(order_id: int) -> Pedido | None:
    return db.session.get(Pedido, order_id, with_for_update=True, populate_existing=True)


def order_payments(order: Pedido) -> list[Pago]:
    db.session.flush()
    return list(
        db.session.scalars(
            select(Pago)
            .where(Pago.ridpedido == order.ridpedido)
            .order_by(Pago.ridpago)
            .execution_options(populate_existing=True)
        ).all()
    )


def _set_totals(order: Pedido, payments: list[Pago]) -> None:
    received = sum(
        (p.montorecibido if p.montorecibido is not None else p.monto for p in payments if p.cuenta), ZERO
    )
    paid = min(quantize2(received), order.total)
    order.montopagado = paid
    order.saldo = quantize2(order.total - paid)

    if any(p.por_revisar for p in payments):
        order.estadopago = "revisar"
    elif paid <= 0:
        order.estadopago = "pending"
    elif paid < order.total:
        order.estadopago = "partial"
    else:
        order.estadopago = "paid"

    if paid > 0 and order.saldo <= 0:
        if order.liquidadoen is None:
            order.liquidadoen = utcnow()
        # "Se lo lleva ahora": al liquidarse queda entregada, sin depender de que la
        # pantalla de cobro siga abierta (es venta de panel: no lleva código de entrega).
        if order.entregainmediata and order.estadopedido in ("Pendiente", "Listo"):
            order.estadopedido = "Entregado"
            if order.envio is not None:
                order.envio.estadoenvio = "Entregado"
    else:
        order.liquidadoen = None


_SUBSTITUTES_RE = re.compile(r"^Sustituye a los cobros ((?:#[0-9]+(?:, )?)+)\.$", re.MULTILINE)


def substituted_ids(payment: Pago) -> set[int]:
    """Cobros CoDi que seguían sin pagarse cuando se creó este: si se paga uno de
    ellos y también este, el cliente pagó dos veces lo mismo."""
    return {
        int(number)
        for group in _SUBSTITUTES_RE.findall(payment.nota or "")
        for number in re.findall(r"[0-9]+", group)
    }


def _cancel_unpayable(order: Pedido, payments: list[Pago]) -> None:
    """Un cobro pendiente deja de ofrecerse si ya no cabe en el saldo o si ya se
    pagó uno que él sustituía. Es local (pey no anula cobros): si alguien lo paga,
    se registra y va a revisión."""
    paid = {p.ridpago for p in payments if p.estado == "Pagado" and p.resolucionrevision != "Rechazado"}
    for payment in payments:
        if payment.estado != "Pendiente" or not payment.es_codi:
            continue
        if payment.monto > order.saldo or substituted_ids(payment) & paid:
            payment.estado = "Cancelado"
            payment.nota = _append_note(payment.nota, "Ya no aplica: se recibió otro pago.")


def recompute_order(order: Pedido) -> list[str]:
    """Recalcula el pedido y, con el primer pago, aparta el stock una sola vez.

    Devuelve los faltantes de inventario detectados en esta llamada; en ese caso
    el primer pago queda marcado `SinStock` (cuenta, pero pide revisión).
    """
    payments = order_payments(order)
    _set_totals(order, payments)

    shortages: list[str] = []
    if order.montopagado > 0 and order.stockapartadoen is None and order.estadopedido != "Cancelado":
        shortages = commit_stock(order)
        order.stockapartadoen = utcnow()
        if shortages:
            first = next((p for p in payments if p.cuenta and p.motivorevision is None), None)
            if first is not None:
                first.motivorevision = "SinStock"
                first.nota = _append_note(first.nota, "Sin stock suficiente: " + ", ".join(shortages))
                _set_totals(order, payments)
    _cancel_unpayable(order, payments)
    db.session.flush()
    return shortages


def _append_note(current: str | None, text: str) -> str:
    return f"{current}\n{text}" if current else text


append_note = _append_note
