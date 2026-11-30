"""Aplicar un pago recibido (webhook o conciliación) y resolver revisiones.

`apply_payment_received` sigue la cascada de D6 y los casos de 3.3. NO hace
commit: quien llama controla la transacción, para que el aviso, el pago, el
pedido, el stock y la alerta queden juntos o no quede nada.

Idempotencia: `pagos.peytransactionid` es único, y la comprobación se repite ya
con la fila bloqueada (webhook y conciliación a la vez).
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal

from sqlalchemy import select

from ..errors import AppError
from ..extensions import db
from ..integrations.pey_client import PaymentNotice
from ..models import Pago, Pedido, QRImprimible, WebhookEvento
from ..models.payment import MOTIVOS_CUENTAN
from ..models.printable_qr import NUMREF_MIN
from ..models.sale import PEDIDO_MAX_ID
from . import printable_qrs
from .alerts import PAYMENT_RECEIVED, PAYMENT_REVIEW, UNMATCHED_PAYMENT, create_alert
from .ledger import append_note, lock_order, order_payments, recompute_order, substituted_ids

APPLIED = "applied"
REVIEW = "review"
DUPLICATE = "duplicate"
UNMATCHED = "unmatched"

CLOCK_TOLERANCE = timedelta(minutes=10)

REVIEW_CODES = {
    "MontoDistinto": "amount_mismatch",
    "QRPagadoDosVeces": "qr_paid_twice",
    "PagoDeMas": "exceeds_balance",
    "PagoTrasCancelar": "paid_after_cancel",
    "SinStock": "insufficient_stock",
    "QRInactivo": "printed_qr_inactive",
}
_REVIEW_TEXT = {
    "MontoDistinto": "el monto no coincide con el cobro",
    "QRPagadoDosVeces": "el mismo QR se pagó dos veces",
    "PagoDeMas": "el pago rebasa el saldo",
    "PagoTrasCancelar": "llegó después de cancelar la venta",
    "SinStock": "no hay stock suficiente",
    "QRInactivo": "el QR impreso ya no estaba vigente",
}


@dataclass
class ApplyResult:
    outcome: str
    payment: Pago | None = None


def transaction_exists(transaction_id: str) -> bool:
    return (
        db.session.scalar(select(Pago.ridpago).where(Pago.peytransactionid == transaction_id)) is not None
    )


def _int(value) -> int | None:
    try:
        text = str(value).strip()
        return int(text) if text.isdigit() else None
    except (TypeError, ValueError):
        return None


def _match(notice: PaymentNotice) -> Pago | QRImprimible | None:
    """Cascada de D6: id del QR/push, metadata, numRef y rango de QR imprimible."""
    # 1) Identificador del QR (o transactionId de la notificación push).
    if notice.codi_qr_id:
        printable = db.session.scalar(select(QRImprimible).where(QRImprimible.codiqrid == notice.codi_qr_id))
        if printable is not None:
            return printable
        payment = db.session.scalar(select(Pago).where(Pago.codiqrid == notice.codi_qr_id))
        if payment is not None:
            return payment
    payment = db.session.scalar(
        select(Pago).where(Pago.codiqrid == notice.transaction_id, Pago.canalcobro == "Push")
    )
    if payment is not None:
        return payment

    num_ref = _int(notice.num_ref)

    # 2) metadata.paymentId, validando que saleId, numRef y folio coincidan.
    payment_id = _int(notice.metadata.get("paymentId"))
    sale_id = _int(notice.metadata.get("saleId"))
    folio = notice.metadata.get("folio")
    if payment_id is not None and sale_id is not None and payment_id <= 2_147_483_647:
        payment = db.session.get(Pago, payment_id)
        if (
            payment is not None
            and payment.ridpedido == sale_id
            and num_ref in (None, sale_id)
            and folio in (None, payment.pedido.folio)
            and _paid_after(notice, payment.fechapago)
        ):
            return payment

    # 3) numRef -> pedido -> el único cobro CoDi sin pagar con el mismo monto.
    if num_ref is not None and 1 <= num_ref <= PEDIDO_MAX_ID:
        candidates = db.session.scalars(
            select(Pago).where(
                Pago.ridpedido == num_ref,
                Pago.metodopago == "CoDi",
                Pago.estado != "Pagado",
                Pago.monto == notice.amount,
            )
        ).all()
        if len(candidates) == 1 and _paid_after(notice, candidates[0].fechapago):
            return candidates[0]

    # 4) QR imprimible: rango reservado de numRef o metadata.
    if num_ref is not None and num_ref >= NUMREF_MIN:
        printable = db.session.scalar(select(QRImprimible).where(QRImprimible.numref == num_ref))
        if printable is not None and _paid_after(notice, printable.creadoen):
            return printable
    printable_id = _int(notice.metadata.get("printableQrId"))
    if printable_id is not None and printable_id <= 2_147_483_647:
        printable = db.session.get(QRImprimible, printable_id)
        if printable is not None and _paid_after(notice, printable.creadoen):
            return printable
    return None


def _paid_after(notice: PaymentNotice, created_at: datetime) -> bool:
    """Sin el identificador del QR o push, un pago no puede ser anterior al cobro:
    evita aplicar transacciones viejas de la misma API key (por ejemplo, tras
    recrear la base, cuando los ids vuelven a empezar)."""
    return notice.date_paid >= created_at - CLOCK_TOLERANCE


def _unmatched_recorded(transaction_id: str) -> bool:
    return (
        db.session.scalar(
            select(WebhookEvento.ridevento).where(
                WebhookEvento.resultado == "SinPedido",
                WebhookEvento.payload["transactionId"].astext == transaction_id,
            ).limit(1)
        )
        is not None
    )


def apply_payment_received(notice: PaymentNotice) -> ApplyResult:
    if transaction_exists(notice.transaction_id):
        return ApplyResult(DUPLICATE)

    target = _match(notice)
    if target is None:
        # El dinero nunca se pierde de vista: queda una alerta (una sola).
        if _unmatched_recorded(notice.transaction_id):
            return ApplyResult(DUPLICATE)
        create_alert(
            UNMATCHED_PAYMENT,
            amount=notice.amount,
            title=f"Pago sin pedido: ${notice.amount}",
            message=(
                f"Llegó un pago de ${notice.amount} que no coincide con ningún cobro "
                f"(transacción {notice.transaction_id}). Revísalo en el portal de pey."
            ),
        )
        return ApplyResult(UNMATCHED)

    if isinstance(target, QRImprimible):
        return printable_qrs.register_payment(target, notice)

    order = lock_order(target.ridpedido)
    if transaction_exists(notice.transaction_id):
        return ApplyResult(DUPLICATE)
    payment = db.session.get(Pago, target.ridpago, with_for_update=True, populate_existing=True)
    recompute_order(order)

    cancelled = order.estadopedido == "Cancelado"
    if payment.estado == "Pagado":
        # Mismo QR pagado dos veces: fila nueva (codiqrid es único y queda nulo).
        original = payment
        payment = Pago(
            ridpedido=order.ridpedido,
            ridqrimprimible=original.ridqrimprimible,
            monto=original.monto,
            tipopago=original.tipopago,
            metodopago="CoDi",
            canalcobro=original.canalcobro,
            concepto=original.concepto,
            referenciapago=original.codiqrid,
            telefonopush=original.telefonopush,
        )
        db.session.add(payment)
        _mark_paid(payment, notice)
        payment.motivorevision = "PagoTrasCancelar" if cancelled else "QRPagadoDosVeces"
    else:
        replaced = payment.estado in ("Cancelado", "Vencido")
        before = payment.estado
        twice = _substitute_already_paid(order, payment)
        _mark_paid(payment, notice)
        if replaced:
            payment.nota = append_note(payment.nota, f"Se pagó un cobro que estaba {before.lower()}.")
        if cancelled:
            payment.motivorevision = "PagoTrasCancelar"
        elif notice.amount != payment.monto:
            payment.motivorevision = "MontoDistinto"
        elif twice:
            payment.motivorevision = "PagoDeMas"
            payment.nota = append_note(payment.nota, "Se pagaron un cobro y el que lo sustituyó.")
        elif order.montopagado + notice.amount > order.total:
            payment.motivorevision = "PagoDeMas"

    shortages = recompute_order(order)
    payment = db.session.get(Pago, payment.ridpago)
    notify(order, payment, notice.amount, shortages)
    return ApplyResult(REVIEW if payment.por_revisar or shortages else APPLIED, payment)


def _substitute_already_paid(order: Pedido, payment: Pago) -> bool:
    """¿Ya se pagó el cobro que este sustituyó, o el que sustituyó a este?"""
    mine = substituted_ids(payment)
    return any(
        other.ridpago != payment.ridpago
        and other.estado == "Pagado"
        and other.resolucionrevision != "Rechazado"
        and (other.ridpago in mine or payment.ridpago in substituted_ids(other))
        for other in order_payments(order)
    )


def _mark_paid(payment: Pago, notice: PaymentNotice) -> None:
    payment.estado = "Pagado"
    payment.montorecibido = notice.amount
    payment.peytransactionid = notice.transaction_id
    payment.trackingkey = (notice.tracking_key or None) and notice.tracking_key[:100]
    payment.pagadoen = notice.date_paid
    db.session.flush()


def notify(order: Pedido, payment: Pago, amount: Decimal, shortages: list[str]) -> None:
    review = payment.por_revisar or bool(shortages)
    customer = order.cliente.nombrecompleto if order.cliente else "Cliente"
    if review:
        reason = _REVIEW_TEXT.get(payment.motivorevision or "SinStock")
        if shortages:
            reason = "no hay stock suficiente: " + ", ".join(shortages)
        title = f"Pago por revisar: ${amount}"
        message = f"Venta {order.folio} ({customer}): {reason}. Revisa antes de entregar."
    else:
        title = f"Recibiste ${amount}"
        message = f"{customer} pagó ${amount} (venta {order.folio}). Saldo: ${order.saldo}."
    create_alert(
        PAYMENT_REVIEW if review else PAYMENT_RECEIVED,
        order=order,
        payment=payment,
        amount=amount,
        title=title,
        message=message,
    )


def resolve_review(payment_id: int, *, decision: str, note: str | None) -> tuple[Pedido, Pago]:
    """Miguel acepta o rechaza un pago en revisión. Rechazar significa que la
    devolución se hace fuera del sistema."""
    try:
        found = db.session.get(Pago, payment_id)
        if found is None:
            raise AppError("Pago no encontrado.", code="NOT_FOUND")
        order = lock_order(found.ridpedido)
        recompute_order(order)
        payment = db.session.get(Pago, payment_id, with_for_update=True, populate_existing=True)
        if not payment.por_revisar:
            raise AppError("Este pago no tiene una revisión pendiente.", code="INVALID_TRANSITION")

        if decision == "accept":
            if order.estadopedido == "Cancelado":
                raise AppError(
                    "La venta está cancelada: devuelve el dinero y marca el pago como rechazado.",
                    code="INVALID_TRANSITION",
                )
            if payment.motivorevision not in MOTIVOS_CUENTAN:
                balance = order.total - order.montopagado
                received = payment.montorecibido if payment.montorecibido is not None else payment.monto
                if received > balance:
                    raise AppError(
                        f"No se puede aceptar: ${received} es mayor al saldo (${balance}).",
                        code="AMOUNT_EXCEEDS_BALANCE",
                        details={"balance": str(balance)},
                    )
            payment.resolucionrevision = "Aceptado"
        else:
            payment.resolucionrevision = "Rechazado"
        if note:
            payment.nota = append_note(payment.nota, note)
        shortages = recompute_order(order)
        if shortages:
            create_alert(
                PAYMENT_REVIEW,
                title="Falta stock",
                message=f"Venta {order.folio}: sin stock suficiente: " + ", ".join(shortages),
                order=order,
                payment=payment,
            )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return order, payment
