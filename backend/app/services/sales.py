"""recompute_sale (D4). create_sale, cancel_sale, list/filter llegan en el paso 2.5."""

from __future__ import annotations

from decimal import Decimal

from ..money import quantize2
from ..timeutil import utcnow
from .stock import commit_stock


def recompute_sale(sale) -> None:
    """D4: amount_paid/balance/payment_status/needs_review se recalculan SIEMPRE
    desde `payments`, nunca se incrementan a mano.

    Cuenta un pago si `status='paid'` y (`review_reason IS NULL` o
    `review_resolution='accepted'`) — 3.2. `amount_paid` nunca supera `total`.

    Nota de alcance (paso 2.6): solo cubre las transiciones pending/expired ->
    paid por saldo en cero. Cancelación y vencimiento por conciliación son los
    pasos 3.2 y 3.3; no se tocan aquí.
    """
    counted = [
        p
        for p in sale.payments
        if p.status == "paid" and (p.review_reason is None or p.review_resolution == "accepted")
    ]
    amount_paid = sum((p.amount_received or Decimal("0") for p in counted), Decimal("0"))
    amount_paid = min(quantize2(amount_paid), sale.total)

    sale.amount_paid = amount_paid
    sale.balance = quantize2(sale.total - amount_paid)

    if amount_paid <= 0:
        sale.payment_status = "pending"
    elif amount_paid < sale.total:
        sale.payment_status = "partial"
    else:
        sale.payment_status = "paid"

    sale.needs_review = any(p.review_reason and p.review_resolution is None for p in sale.payments)

    if sale.status in ("pending", "expired") and sale.balance <= 0:
        sale.status = "paid"
        if sale.settled_at is None:
            sale.settled_at = utcnow()

    if amount_paid > 0 and sale.stock_committed_at is None:
        commit_stock(sale)
        sale.stock_committed_at = utcnow()
