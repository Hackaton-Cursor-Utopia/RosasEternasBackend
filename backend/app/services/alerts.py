"""create_alert (D3). list_unacked/ack llegan en el paso 3.4."""

from __future__ import annotations

from decimal import Decimal

from ..extensions import db
from ..models.alert import Alert


def create_alert(
    kind: str,
    *,
    title: str,
    message: str,
    sale=None,
    payment=None,
    amount: Decimal | None = None,
) -> Alert:
    alert = Alert(
        kind=kind,
        sale_id=sale.id if sale is not None else None,
        payment_id=payment.id if payment is not None else None,
        amount=amount,
        title=title,
        message=message,
    )
    db.session.add(alert)
    return alert
