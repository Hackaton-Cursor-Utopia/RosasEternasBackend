"""Tienda pública: catálogo, pedido con CoDi y página de estado por token.

Sin sesión, con límite de peticiones y sin datos de clientes guardados: quien
compra solo sabe lo que él mismo mandó (el teléfono puede ser de otra persona).
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from flask import Blueprint, Response, current_app, jsonify, request
from pydantic import BaseModel, ConfigDict, Field

from ..extensions import db, limiter
from ..http import bool_arg, int_arg, parse_body, text_arg
from ..money import quantize2, to_str
from ..schemas.products import serialize_shop_product
from ..schemas.sales import (
    CustomerIn,
    CustomItemIn,
    DedicationIn,
    DeliveryIn,
    ExtraIn,
    SaleCreateIn,
    SaleItemIn,
    serialize_payment,
    visible_qr,
)
from ..services.idempotency import idempotent
from ..security import is_authenticated, mask_phone
from ..services import delivery as delivery_slots, settings, share, shop
from ..services.sales import deposit_preview, derived_status, get_order, quote_preview
from ..timeutil import iso_z

bp = Blueprint("shop", __name__)


class ShopItemIn(BaseModel):
    """En la tienda no hay venta express: solo catálogo o ramo personalizado."""

    model_config = ConfigDict(extra="forbid")

    product_id: int | None = Field(default=None, ge=1, le=2_147_483_647)
    custom: CustomItemIn | None = None
    qty: int = Field(default=1, ge=1, le=20)
    extras: list[ExtraIn] = Field(default_factory=list, max_length=10)
    dedication: DedicationIn | None = None


class ShopOrderIn(BaseModel):
    items: list[ShopItemIn] = Field(min_length=1, max_length=20)
    customer: CustomerIn
    delivery: DeliveryIn | None = None
    pay_method: Literal["qr", "push"] = "qr"
    payment_plan: Literal["full", "deposit"] = "full"
    expected_total: Decimal | None = None
    notes: str = Field(default="", max_length=500)
    # Aceptación del aviso de privacidad (casilla del checkout). Sin ella no se cobra.
    acepta_privacidad: bool = False


class ShopRetryIn(BaseModel):
    pay_method: Literal["qr", "push"] = "qr"


class ShopQuoteIn(BaseModel):
    items: list[ShopItemIn] = Field(min_length=1, max_length=20)
    delivery_type: Literal["pickup", "delivery"] = "pickup"


class PanelQuoteIn(BaseModel):
    """Con sesión se admiten los mismos renglones que POST /api/sales."""

    items: list[SaleItemIn] = Field(min_length=1, max_length=50)
    delivery_type: Literal["pickup", "delivery"] = "pickup"


def _payment_view(payment) -> dict | None:
    if payment is None:
        return None
    data = serialize_payment(payment)
    return {
        "method": data["method"],
        "status": data["status"],
        "amount": data["amount"],
        "qr_string": visible_qr(payment) if payment.canalcobro == "QR" else None,
        "push_phone_masked": mask_phone(payment.telefonopush),
        "expires_at": data["expires_at"],
    }


@bp.route("/api/shop/products", methods=["GET"])
@limiter.limit("60 per minute")
def products():
    items = shop.catalog_products(q=text_arg("q"), seasonal=bool_arg("seasonal"))
    return jsonify({"items": [serialize_shop_product(p) for p in items]})


def _jpeg(data: bytes) -> Response:
    response = Response(data, mimetype="image/jpeg")
    response.headers["Cache-Control"] = "public, max-age=86400"
    return response


@bp.route("/api/shop/share/ramo/<int:product_id>.jpg", methods=["GET"])
@limiter.limit("120 per minute")
def share_ramo(product_id: int):
    """Vista previa 1200x630 de un ramo (la piden los robots de WhatsApp, Facebook, etc.)."""
    data = share.ramo_image(product_id) if product_id <= 2_147_483_647 else None
    return _jpeg(data if data is not None else share.tienda_image())


@bp.route("/api/shop/share/favoritos.jpg", methods=["GET"])
@limiter.limit("120 per minute")
def share_favoritos():
    return _jpeg(share.favoritos_image(share.parse_ids(request.args.get("ramos"))))


@bp.route("/api/shop/share/tienda.jpg", methods=["GET"])
@limiter.limit("120 per minute")
def share_tienda():
    return _jpeg(share.tienda_image())


@bp.route("/api/shop/quote", methods=["POST"])
@limiter.limit("60 per minute", exempt_when=is_authenticated)
def quote():
    """Totales calculados por el servidor antes de confirmar. No crea nada."""
    admin = is_authenticated()
    data = parse_body(PanelQuoteIn if admin else ShopQuoteIn)
    items = data.items
    if not admin:  # se completan los campos que la tienda no admite
        items = [SaleItemIn.model_validate(item.model_dump(exclude_none=True)) for item in items]
    result = quote_preview(items, ship=data.delivery_type == "delivery")
    allowed = admin or current_app.config["SHOP_ALLOW_DEPOSIT"]
    percent = settings.deposit_percent()
    total = Decimal(result["total"])
    deposit = deposit_preview(total, percent) if allowed else None
    # Atajos del punto de venta (anticipo 30 % o 50 %; otro monto lo escribe Miguel).
    options = (
        [
            {"percent": pct, "amount": to_str(deposit_preview(total, Decimal(pct)))}
            for pct in (30, 50)
        ]
        if allowed
        else []
    )
    db.session.rollback()  # solo lectura
    return jsonify(
        {
            **result,
            "deposit_allowed": allowed,
            "deposit_percent": format(percent.normalize(), "f"),
            "deposit_amount": to_str(deposit),
            "deposit_options": options,
        }
    )


@bp.route("/api/shop/slots", methods=["GET"])
@limiter.limit("60 per minute")
def slots():
    """Horarios de entrega (un pedido por bloque). Público: no dice quién apartó cada uno."""
    days = int_arg("days", 21, minimum=1, maximum=60)
    made_to_order = bool_arg("made_to_order") or False
    result = delivery_slots.list_days(days=days, made_to_order=made_to_order)
    db.session.rollback()  # solo lectura
    return jsonify({"timezone": "America/Mexico_City", "days": result})


@bp.route("/api/shop/orders", methods=["POST"])
@limiter.limit("5 per minute;20 per hour")
@idempotent
def create_order():
    data = parse_body(ShopOrderIn)
    shop.check_privacy(data.acepta_privacidad)
    shop.check_plan(data.payment_plan)
    body = {
        "payment_plan": data.payment_plan,
        "items": [item.model_dump(exclude_none=True) for item in data.items],
        "customer": data.customer.model_dump(),
        "charge": {"method": data.pay_method},
        "expected_total": data.expected_total,
        "notes": data.notes,
        "delivery": data.delivery.model_dump() if data.delivery else None,
    }
    if data.payment_plan == "deposit":
        body["deposit"] = {"type": "percent", "value": settings.deposit_percent()}
    result = shop.create_shop_order(SaleCreateIn.model_validate(body))
    order = get_order(result.order.ridpedido)
    payment = next((p for p in order.pagos if p.estado == "Pendiente"), None)
    origin = (current_app.config.get("APP_ORIGIN") or "").split(",")[0].strip().rstrip("/")
    return (
        jsonify(
            {
                "order_token": result.token,
                "folio": order.folio,
                "order_number": order.ridpedido,
                # La ruta de la página de estado la define el front.
                "status_url": f"{origin}/pedidos?token={result.token}",
                "status_api": f"/api/shop/orders/{result.token}",
                "total": to_str(order.total),
                "shipping_cost": to_str(order.costoenvio),
                "payment": _payment_view(payment),
            }
        ),
        201,
    )


@bp.route("/api/shop/orders/<token>", methods=["GET"])
@limiter.limit("60 per minute")
def order_status(token: str):
    order = shop.order_by_token(token)
    current = shop.active_charge(order.pagos)
    status = derived_status(order, order.pagos)
    return jsonify(
        {
            "order_number": order.ridpedido,
            "folio": order.folio,
            "status": status,
            "order_status": order.estadopedido,
            "payment_status": order.estadopago,
            "payment_plan": "deposit" if order.modalidadpago == "Anticipo" else "full",
            "total": to_str(order.total),
            "shipping_cost": to_str(order.costoenvio),
            "amount_paid": to_str(order.montopagado),
            "balance": to_str(order.saldo),
            "items": [
                {
                    "name": d.nombreproducto,
                    "qty": d.cantidad,
                    "unit_price": to_str(quantize2(d.total / d.cantidad)),
                    "extras": [e.item.nombreitem for e in d.extras],
                }
                for d in order.detalles
            ],
            "payment": _payment_view(current),
            "can_retry": current is None and status in ("pending", "expired"),
            "created_at": iso_z(order.fechapedido),
            "scheduled_at": iso_z(order.fechaentregaprogramada),
            "delivery_type": "delivery" if order.tipoentrega == "Envio" else "pickup",
            # Prueba de entrega: solo la ve quien ya pagó (con el token del pedido).
            "delivery_code": delivery_slots.public_delivery_code(order),
        }
    )


@bp.route("/api/shop/orders/<token>/payments", methods=["POST"])
@limiter.limit("5 per minute;20 per hour")
@idempotent
def retry(token: str):
    data = parse_body(ShopRetryIn)
    _, payment = shop.retry_payment(token, data.pay_method)
    return jsonify({"payment": _payment_view(payment)}), 201
