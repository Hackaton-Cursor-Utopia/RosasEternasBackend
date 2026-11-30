"""Alertas de pago (D3): se consultan por polling hasta que Miguel las reconoce."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import select, update

from ..extensions import db
from ..models import Alerta
from ..timeutil import utcnow

PAYMENT_RECEIVED = "PagoRecibido"
PAYMENT_REVIEW = "PagoEnRevision"
UNMATCHED_PAYMENT = "PagoSinPedido"

KIND_CODES = {
    PAYMENT_RECEIVED: "payment_received",
    PAYMENT_REVIEW: "payment_review",
    UNMATCHED_PAYMENT: "unmatched_payment",
}
MAX_ALERTS = 20


def create_alert(
    kind: str,
    *,
    title: str,
    message: str,
    order=None,
    payment=None,
    amount: Decimal | None = None,
) -> Alerta:
    alert = Alerta(
        tipoalerta=kind,
        ridpedido=order.ridpedido if order is not None else None,
        ridpago=payment.ridpago if payment is not None else None,
        monto=amount,
        titulo=title[:100],
        mensaje=message,
    )
    db.session.add(alert)
    return alert


def list_alerts(*, only_unread: bool = True, limit: int = MAX_ALERTS) -> list[Alerta]:
    query = select(Alerta)
    if only_unread:
        # Primero las más antiguas: ninguna se queda sin mostrar.
        query = query.where(Alerta.leidaen.is_(None)).order_by(Alerta.creadaen, Alerta.ridalerta)
    else:
        query = query.order_by(Alerta.creadaen.desc(), Alerta.ridalerta.desc())
    return list(db.session.scalars(query.limit(limit)).all())


def acknowledge(ids: list[int]) -> int:
    result = db.session.execute(
        update(Alerta).where(Alerta.ridalerta.in_(ids), Alerta.leidaen.is_(None)).values(leidaen=utcnow())
    )
    db.session.commit()
    return result.rowcount
