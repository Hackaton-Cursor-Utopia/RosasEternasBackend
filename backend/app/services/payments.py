"""apply_payment_received: cascada de matching (D6) + idempotencia (D8) + casos
especiales (3.3), según el pseudocódigo de la sección 3.4 del diseño.

NO hace commit: quien llama (el blueprint de webhooks, y más adelante la
conciliación del paso 3.3) controla la transacción completa, para que guardar
el webhook, aplicar el pago y crear la alerta queden en una sola transacción.

Simplificaciones de este primer corte (ver DECISIONES.md):
- El candado de filas usa `with_for_update` directo sobre lo ya encontrado por
  `_match_payment`, no un bloqueo desde el inicio de la búsqueda (aceptable:
  conciliación con `pg_try_advisory_lock` llega en el paso 3.3).
- `numRef >= 9_000_000` (QR imprimible) no se resuelve todavía: no hay manera
  de crear uno hasta el paso 3.5, así que esa rama no puede alcanzarse en la
  práctica. Se deja el comentario para que quede fiel a D6.
- Cancelación/vencimiento (status -> cancelled/expired) son los pasos 3.2/3.3;
  recompute_sale aquí solo cubre pending/expired -> paid por saldo en cero.
"""

from __future__ import annotations

from ..extensions import db
from ..integrations.pey_client import PaymentNotice
from ..models.payment import Payment
from ..models.sale import Sale
from .alerts import create_alert
from .sales import recompute_sale


def _match_payment(notice: PaymentNotice) -> Payment | None:
    # 1) codi_qr_id: el más confiable, si pey lo manda (⚠ A CONFIRMAR CON DOCS DE PEY).
    if notice.codi_qr_id:
        candidates = Payment.query.filter_by(codi_qr_id=notice.codi_qr_id).all()
        if len(candidates) == 1:
            return candidates[0]
        if len(candidates) > 1:
            pending = [p for p in candidates if p.status == "pending"]
            if len(pending) == 1:
                return pending[0]
            # Ya hay uno o más pagados con este QR: se usa el más reciente como
            # plantilla para el caso "qr_paid_twice" (3.3).
            return max(candidates, key=lambda p: p.id)

    # 2) metadata.paymentId, validando que metadata.saleId coincida (D6).
    if notice.metadata:
        payment_id = notice.metadata.get("paymentId")
        if payment_id is not None:
            payment = db.session.get(Payment, payment_id)
            if payment is not None and notice.metadata.get("saleId") == payment.sale_id:
                return payment

    # 3) numRef -> venta -> el único cobro pending/expired con el mismo monto.
    if notice.num_ref:
        try:
            num_ref_int = int(notice.num_ref)
        except (TypeError, ValueError):
            num_ref_int = None
        if num_ref_int is not None and num_ref_int < 9_000_000:
            sale = db.session.get(Sale, num_ref_int)
            if sale is not None:
                candidates = [
                    p for p in sale.payments if p.status in ("pending", "expired") and p.amount == notice.amount
                ]
                if len(candidates) == 1:
                    return candidates[0]
        # 4) numRef >= 9_000_000: QR imprimible (D10, paso 3.5 — no implementado todavía).

    # 5) nada coincidió: unmatched.
    return None


def apply_payment_received(notice: PaymentNotice, source: str) -> str:
    """Devuelve "applied" | "review" | "duplicate" | "unmatched" (3.4).

    `source` es "webhook" o "reconcile" (paso 3.3); por ahora solo se usa para
    quien llama, no cambia el comportamiento.
    """
    if Payment.query.filter_by(pey_transaction_id=notice.transaction_id).first() is not None:
        return "duplicate"

    payment = _match_payment(notice)
    if payment is None:
        create_alert(
            "unmatched_payment",
            amount=notice.amount,
            title="Pago sin coincidencia",
            message=(
                f"Llegó un pago de ${notice.amount} que no coincide con ningún cobro "
                f"(transacción {notice.transaction_id})."
            ),
        )
        return "unmatched"

    sale = db.session.get(Sale, payment.sale_id, with_for_update=True)
    payment = db.session.get(Payment, payment.id, with_for_update=True)

    if payment.status == "paid":
        # Mismo QR pagado dos veces (3.3): renglón nuevo, no cuenta en amount_paid.
        payment = Payment(
            sale=sale,
            kind=payment.kind,
            method=payment.method,
            amount=payment.amount,
            codi_qr_id=payment.codi_qr_id,
        )
        db.session.add(payment)
        db.session.flush()
        _mark_paid(payment, notice)
        payment.review_reason = "qr_paid_twice"
    else:
        _mark_paid(payment, notice)
        if sale.status == "cancelled":
            payment.review_reason = "paid_after_cancel"
        elif notice.amount != payment.amount:
            payment.review_reason = "amount_mismatch"
        elif sale.amount_paid + notice.amount > sale.total:
            payment.review_reason = "exceeds_balance"

    recompute_sale(sale)

    create_alert(
        "payment_review" if payment.review_reason else "payment_received",
        sale=sale,
        payment=payment,
        amount=notice.amount,
        title="Pago por revisar" if payment.review_reason else "¡Pago recibido!",
        message=_alert_message(sale, payment, notice),
    )

    return "review" if payment.review_reason else "applied"


def _mark_paid(payment: Payment, notice: PaymentNotice) -> None:
    payment.status = "paid"
    payment.amount_received = notice.amount
    payment.pey_transaction_id = notice.transaction_id
    payment.tracking_key = notice.tracking_key
    payment.paid_at = notice.date_paid


def _alert_message(sale: Sale, payment: Payment, notice: PaymentNotice) -> str:
    if payment.review_reason:
        return f"Venta #{sale.id}: pago de ${notice.amount} necesita revisión ({payment.review_reason})."
    return f"Venta #{sale.id}: se recibió ${notice.amount}. Saldo: ${sale.balance}."
