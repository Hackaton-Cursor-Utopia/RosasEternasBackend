"""/api/pagos/*: contrato del front actual para cobrar y consultar por folio.

El monto lo decide el servidor. No hay respuestas simuladas: si pey falla, la
respuesta es un error.
"""

from __future__ import annotations

from datetime import timedelta

from flask import Blueprint, jsonify

from ..errors import AppError
from ..extensions import limiter
from ..http import parse_body
from ..money import positive_money, to_number
from ..schemas.legacy import LegacyPushIn, LegacyQrIn
from ..services.idempotency import idempotent
from ..security import is_authenticated, login_required, mask_phone
from ..services import customers
from ..services.charges import charge_and_commit
from ..services.shop import next_amount
from ..timeutil import iso_z
from .pedidos import order_by_folio

bp = Blueprint("pagos", __name__)

# Un segundo clic antes de este plazo reutiliza la notificación ya enviada.
RESEND_AFTER = timedelta(seconds=60)
# Un QR pendiente se reutiliza mientras le quede al menos este tiempo.
QR_REUSE_MARGIN = timedelta(minutes=2)


@bp.route("/api/pagos/solicitar-codi", methods=["POST"])
@limiter.limit("5 per minute;30 per hour", exempt_when=is_authenticated)
@idempotent
def solicitar_codi():
    """Notificación push de CoDi al celular del cliente del pedido."""
    data = parse_body(LegacyPushIn)
    phone = customers.normalize_phone(data.telefono)
    if phone is None:
        raise AppError(
            "El teléfono debe tener 10 dígitos.", details={"fields": {"telefono": "10 dígitos"}}
        )
    admin = is_authenticated()
    order = order_by_folio(data.folio)
    # Sin sesión, solo se envía al teléfono registrado en ese pedido.
    if order is None or (not admin and order.cliente.telefono != phone):
        raise AppError("No encontramos un pedido con ese folio y teléfono.", code="NOT_FOUND")
    if order.estadopedido == "Cancelado" or order.saldo <= 0:
        raise AppError("Este pedido ya no admite pagos.", code="SALE_NOT_PAYABLE")

    # Sin sesión se ignora `monto`: toca el anticipo o el saldo.
    amount = positive_money(data.monto) if admin and data.monto is not None else next_amount(order)
    _, payment, _ = charge_and_commit(
        order.ridpedido,
        method="push",
        amount=amount,
        phone=phone,
        # Un segundo clic no manda otra notificación; pasado un minuto sí ("reenviar").
        reuse_if=lambda p, now: now - p.fechapago < RESEND_AFTER,
    )

    return jsonify(
        {
            "ok": True,
            "mensaje": f"Notificación CoDi de ${payment.monto} MXN enviada al celular {mask_phone(phone)}.",
            "estatus": "SOLICITUD_ENVIADA",
            "pushId": payment.codiqrid,
            "paymentId": payment.ridpago,
            "montoCobrado": to_number(payment.monto),
            "expiresAt": iso_z(payment.venceen),
        }
    )


@bp.route("/api/pagos/solicitar-qr", methods=["POST"])
@login_required
@idempotent
def solicitar_qr():
    """QR CoDi para un pedido ya registrado (cobro en mostrador)."""
    data = parse_body(LegacyQrIn)
    order = order_by_folio(data.folio)
    if order is None:
        raise AppError(
            "Primero registra el pedido: el servidor calcula el monto antes de crear el QR.",
            code="NOT_FOUND",
        )
    amount = positive_money(data.monto) if data.monto is not None else next_amount(order)
    # Si ya hay un QR vigente por ese monto se vuelve a mostrar (no se duplica el cobro).
    _, payment, _ = charge_and_commit(
        order.ridpedido,
        method="qr",
        amount=amount,
        reuse_if=lambda p, now: p.venceen - now > QR_REUSE_MARGIN,
    )
    return jsonify(
        {
            "ok": True,
            "folio": order.folio,
            "qrString": payment.qrstring,
            "codiQrId": payment.codiqrid,
            "paymentId": payment.ridpago,
            "montoCobrado": to_number(payment.monto),
            "montoOriginal": to_number(payment.monto),
            "expiresAt": iso_z(payment.venceen),
        }
    )


@bp.route("/api/pagos/estado/<folio>", methods=["GET"])
@limiter.limit("60 per minute", exempt_when=is_authenticated)
def estado_pago(folio: str):
    """Polling de la pantalla de cobro. No expone datos del cliente.

    APROBADO solo cuando el saldo quedó pagado. Con un anticipo recibido y saldo
    pendiente responde PENDIENTE y `anticipoPagado: true`.
    """
    clean = folio.strip().lstrip("#").upper()[:20]
    order = order_by_folio(folio)
    if order is None:
        return jsonify({"folio": clean, "estatus": "PENDIENTE", "monto": 0})
    alive = order.estadopedido != "Cancelado"
    approved = alive and order.saldo <= 0 and order.montopagado > 0
    return jsonify(
        {
            "folio": order.folio,
            "estatus": "APROBADO" if approved else "PENDIENTE",
            "monto": to_number(order.montopagado),
            "saldo": to_number(order.saldo),
            "anticipoPagado": alive and order.montopagado > 0 and order.saldo > 0,
            "revisar": order.estadopago == "revisar",
            "fechaPago": iso_z(order.liquidadoen) if approved else None,
        }
    )
