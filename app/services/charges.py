"""Cobros de un pedido: QR CoDi, notificación push o pago manual.

`create_charge` no hace commit: quien llama controla la transacción, de modo
que si pey falla no queda ningún cobro ni pedido a medias (D7). Un cobro nuevo
cancela localmente el CoDi pendiente anterior (3.2); pey no ofrece cómo anular
un QR o push, así que un pago tardío del anterior se registra igual.
"""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

from flask import current_app

from ..errors import AppError
from ..extensions import db
from ..integrations import pey_client
from ..models import Pago, Pedido
from ..money import ZERO, positive_money, quantize2
from ..timeutil import utcnow
from . import customers, push_attempts
from .ledger import append_note, order_payments, recompute_order

DEFAULT_PUSH_MINUTES = 15
MIN_MINUTES = pey_client.MIN_EXPIRATION_SECONDS // 60
MAX_MINUTES = 7 * 24 * 60

MANUAL_METHODS = {"cash": "Efectivo", "transfer": "Transferencia"}


def _substitutes_note(ids: list[int]) -> str:
    return "Sustituye a los cobros " + ", ".join(f"#{i}" for i in ids) + "."


def concept_for(order_id: int) -> str:
    return f"Dulce Eternidad #{order_id}"


def expiration_seconds(minutes: int | None) -> int:
    minutes = minutes or current_app.config["QR_DEFAULT_EXPIRATION_MIN"]
    if not MIN_MINUTES <= minutes <= MAX_MINUTES:
        raise AppError(
            f"La vigencia debe estar entre {MIN_MINUTES} minutos y 7 días.",
            details={"fields": {"expiration_minutes": f"{MIN_MINUTES} a {MAX_MINUTES}"}},
        )
    return minutes * 60


def _kind(order: Pedido, amount: Decimal) -> str:
    if order.montopagado > 0:
        return "Saldo"
    return "Total" if amount == order.total else "Anticipo"


def create_charge(
    order: Pedido,
    *,
    method: str,
    amount: Decimal | None = None,
    phone: str | None = None,
    expiration_minutes: int | None = None,
    manual_method: str | None = None,
    note: str | None = None,
    fingerprint: str | None = None,
) -> Pago:
    """`order` debe venir bloqueado (o recién creado) y con montos al día."""
    if order.estadopedido == "Cancelado":
        raise AppError("El pedido está cancelado.", code="SALE_NOT_PAYABLE")
    balance = quantize2(order.total - order.montopagado)
    if balance <= ZERO:
        raise AppError("El pedido ya está liquidado.", code="SALE_NOT_PAYABLE")

    amount = positive_money(amount) if amount is not None else balance
    if amount > balance:
        raise AppError(
            f"El monto (${amount}) es mayor al saldo pendiente (${balance}).",
            code="AMOUNT_EXCEEDS_BALANCE",
            details={"balance": str(balance)},
        )

    kind = _kind(order, amount)
    if kind == "Anticipo":
        customer = order.cliente
        if customer is None or customers.is_walk_in(customer) or not customer.telefono:
            raise AppError(
                "Un anticipo necesita el nombre y el teléfono del cliente.",
                details={"fields": {"customer": "Requerido para anticipos"}},
            )
        order.modalidadpago = "Anticipo"

    if method == "manual":
        if not current_app.config["ALLOW_MANUAL_PAYMENTS"]:
            raise AppError("Los pagos manuales están desactivados.", code="INVALID_TRANSITION")
    elif method == "push":
        phone = customers.normalize_phone(phone or (order.cliente.telefono if order.cliente else None))
        if phone is None:
            raise AppError(
                "Se necesita un teléfono de 10 dígitos para cobrar con notificación.",
                details={"fields": {"phone": "10 dígitos"}},
            )
    elif method != "qr":
        raise AppError("Método de cobro no soportado.", details={"fields": {"method": "qr, push o manual"}})

    # Un solo cobro CoDi pendiente por pedido.
    previous_payments = order_payments(order)
    for previous in previous_payments:
        if previous.estado == "Pendiente" and previous.es_codi:
            previous.estado = "Cancelado"
            previous.nota = append_note(previous.nota, "Reemplazado por un cobro nuevo.")
    unpaid = [p.ridpago for p in previous_payments if p.es_codi and p.estado != "Pagado"]
    if unpaid:
        note = append_note(note, _substitutes_note(unpaid))

    concept = concept_for(order.ridpedido)
    payment = Pago(
        ridpedido=order.ridpedido,
        monto=amount,
        tipopago=kind,
        metodopago="CoDi",
        canalcobro={"qr": "QR", "push": "Push", "manual": "Manual"}[method],
        concepto=concept,
        estado="Pendiente",
        nota=note or None,
    )

    if method == "manual":
        payment.metodopago = MANUAL_METHODS[manual_method or "cash"]
        payment.estado = "Pagado"
        payment.montorecibido = amount
        payment.pagadoen = utcnow()
        db.session.add(payment)
        db.session.flush()
        return payment

    seconds = expiration_seconds(
        expiration_minutes or (DEFAULT_PUSH_MINUTES if method == "push" else None)
    )
    pey_client.check_amount(amount)
    db.session.add(payment)
    db.session.flush()  # hace falta ridpago para la metadata
    metadata = {"saleId": order.ridpedido, "paymentId": payment.ridpago, "folio": order.folio}
    started = utcnow()

    if method == "qr":
        result = pey_client.create_qr(
            amount, concept, num_ref=order.ridpedido, expiration_seconds=seconds, metadata=metadata
        )
        payment.codiqrid = result.codi_qr_id
        payment.qrstring = result.qr_string
    else:
        result = _send_push(
            amount,
            concept,
            phone,
            fingerprint=fingerprint,
            num_ref=order.ridpedido,
            expiration_seconds=seconds,
            metadata=metadata,
        )
        # Para el push, codiqrid guarda el transactionId que devuelve pey.
        payment.codiqrid = result.transaction_id
        payment.telefonopush = phone
    payment.venceen = started + timedelta(seconds=seconds)
    db.session.flush()
    return payment


def _send_push(amount, concept: str, phone: str, *, fingerprint: str | None = None, **kwargs):
    """Anota el intento antes de llamar a pey y respeta el límite por teléfono."""
    attempt = push_attempts.register_attempt(phone, kwargs["num_ref"], fingerprint)
    try:
        result = pey_client.create_push(amount, concept, phone, **kwargs)
    except pey_client.PeyError as exc:
        if exc.retriable and exc.status != 429:  # no se sabe si pey la envió
            push_attempts.record_outcome(attempt, push_attempts.UNCONFIRMED)
            raise AppError(
                "pey no confirmó la notificación y puede haber llegado al celular. "
                "Revísalo antes de reenviar.",
                code="PEY_UNAVAILABLE",
                details={"push_may_have_been_sent": True, "retry_after_seconds": 60},
            ) from exc
        raise
    push_attempts.record_outcome(attempt, push_attempts.SENT)
    return result


def _reusable_charge(order: Pedido, *, method: str, amount, phone: str | None, rule) -> Pago | None:
    """Cobro CoDi pendiente igual al pedido que todavía sirve (según `rule`)."""
    if method not in ("qr", "push"):
        return None
    balance = quantize2(order.total - order.montopagado)
    amount = amount if amount is not None else balance
    if balance <= ZERO or amount > balance:
        return None  # create_charge responde 409
    if method == "push":
        phone = customers.normalize_phone(phone or (order.cliente.telefono if order.cliente else None))
    now = utcnow()
    for payment in reversed(order_payments(order)):
        if (
            payment.estado == "Pendiente"
            and payment.canalcobro == {"qr": "QR", "push": "Push"}[method]
            and payment.monto == amount
            and (method == "qr" or payment.telefonopush == phone)
            and payment.venceen is not None
            and payment.venceen > now
            and rule(payment, now)
        ):
            return payment
    return None


def charge_and_commit(order_id: int, *, reuse_if=None, **kwargs) -> tuple[Pedido, Pago, bool]:
    """Bloquea el pedido, cobra, recalcula y confirma. Devuelve (pedido, cobro,
    reutilizado).

    `reuse_if(pago, ahora)`: si ya hay un cobro pendiente igual que la cumpla, se
    devuelve sin llamar a pey (se revisa con el pedido bloqueado, así dos clics
    simultáneos no generan dos cobros).
    """
    from .alerts import PAYMENT_REVIEW, create_alert
    from .ledger import lock_order

    try:
        order = lock_order(order_id)
        if order is None:
            raise AppError("Venta no encontrada.", code="NOT_FOUND")
        recompute_order(order)
        if reuse_if is not None:
            current = _reusable_charge(
                order,
                method=kwargs.get("method"),
                amount=kwargs.get("amount"),
                phone=kwargs.get("phone"),
                rule=reuse_if,
            )
            if current is not None:
                db.session.commit()
                return order, current, True
        payment = create_charge(order, **kwargs)
        shortages = recompute_order(order)
        if shortages:
            create_alert(
                PAYMENT_REVIEW,
                title="Falta stock",
                message=f"Venta {order.folio}: sin stock suficiente: " + ", ".join(shortages),
                order=order,
                payment=payment,
                amount=payment.montorecibido,
            )
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return order, payment, False
