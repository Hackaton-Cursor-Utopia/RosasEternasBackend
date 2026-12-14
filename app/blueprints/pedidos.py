"""/api/pedidos: contrato del front actual sobre el mismo servicio de ventas.

Reglas: los montos los calcula el servidor (se ignoran `total`, `pagadoHoy` y
`saldoRestante` del navegador); nada queda pagado sin una fila en `pagos`; ver
y modificar pedidos requiere sesión.
"""

from __future__ import annotations

import re

from flask import Blueprint, jsonify
from sqlalchemy import func, not_, select

from ..errors import AppError
from ..extensions import db, limiter
from ..http import int_arg, json_object, parse_body
from ..models import Pedido, Producto
from ..money import to_number
from ..schemas.legacy import (
    LegacyOrderIn,
    LegacySettleIn,
    LegacyStatusIn,
    colors_description,
    parse_address,
    public_contact,
    serialize_pedido,
)
from ..schemas.sales import SaleCreateIn
from ..services.idempotency import idempotent
from ..security import is_authenticated, login_required
from ..services import catalog, customers, settings, shop
from ..services.charges import charge_and_commit
from ..services.sales import (
    create_sale,
    full_load,
    get_order,
    set_order_status_and_charge_balance,
    unpaid_shop_order,
)

bp = Blueprint("pedidos", __name__)

_CUSTOM_NAME = re.compile(r"^ramo\s+(?:personalizado\s+)?(\d{1,3})\s+rosas", re.IGNORECASE)
_WALK_IN_NAMES = {"", "cliente mostrador", "cliente de mostrador"}
_STATUS = {"taller": "Taller", "listo": "Listo", "envio": "EnRuta", "entregado": "Entregado"}
_MANUAL = {"efectivo": "cash", "transferencia": "transfer"}


def order_by_folio(folio: str) -> Pedido | None:
    clean = folio.strip().lstrip("#").upper()
    if not clean or len(clean) > 20 or "\x00" in clean:
        return None
    return db.session.scalar(select(Pedido).where(Pedido.folio == clean).options(*full_load()))


def _require_order(folio: str) -> Pedido:
    order = order_by_folio(folio)
    if order is None:
        raise AppError("Pedido no encontrado.", code="NOT_FOUND")
    return order


def _find_product(data: LegacyOrderIn) -> Producto | None:
    if data.productoId is not None and str(data.productoId).isdigit():
        product_id = int(str(data.productoId))
        if product_id <= 2_147_483_647:
            return db.session.get(Producto, product_id)
    matches = db.session.scalars(
        select(Producto).where(
            func.lower(Producto.nombreramo) == data.productoNombre.lower(), Producto.activo.is_(True)
        )
    ).all()
    if len(matches) > 1:
        raise AppError(
            "Hay varios arreglos con ese nombre: envía productoId.",
            details={"fields": {"productoId": "Requerido"}},
        )
    return matches[0] if matches else None


def _item(data: LegacyOrderIn) -> dict:
    item: dict = {
        "qty": data.cantidad,
        "description": colors_description(data),
        "extras": [{"key": key} for key in data.extras],
        "dedication": {
            "to": data.dedicatoriaPara,
            "from": data.dedicatoriaDe,
            "message": data.dedicatoriaMensaje,
        },
    }
    product = _find_product(data)
    if product is not None:
        item["product_id"] = product.ridproducto
        return item

    match = _CUSTOM_NAME.match(data.productoNombre)
    if match:
        custom = {"roses": int(match.group(1)), "name": data.productoNombre}
        # Un color simple se liga al catálogo; el bicolor queda solo en el texto.
        for field, catalog_name, value in (
            ("rose_color", catalog.ROSE_COLORS, data.colorRosas),
            ("paper", catalog.PAPERS, data.colorPapel),
            ("ribbon", catalog.RIBBONS, data.colorMono),
        ):
            option = catalog.find_item(catalog_name, value)
            if option is not None:
                custom[field] = option.riddescriptivo
        item["custom"] = custom
        return item

    raise AppError(
        "No se reconoce el arreglo. Envía productoId (o actualiza el catálogo).",
        code="NOT_FOUND",
        details={"fields": {"productoNombre": "No coincide con un arreglo activo"}},
    )


def _sale_input(data: LegacyOrderIn, *, admin: bool) -> SaleCreateIn:
    name = (data.clienteNombre or "").strip()
    phone = customers.normalize_phone(data.clienteTelefono)
    customer = None
    # El Vendedor Express manda un nombre y teléfono de relleno para mostrador.
    if not (admin and name.lower() in _WALK_IN_NAMES):
        if not name or phone is None:
            if not admin or data.modalidad == "anticipo":
                raise AppError(
                    "Se necesitan el nombre y un teléfono de 10 dígitos.",
                    details={"fields": {"clienteNombre": "Requerido", "clienteTelefono": "10 dígitos"}},
                )
        else:
            customer = {
                "name": name,
                "phone": phone,
                "email": data.clienteCorreo or None,
                "accepts_whatsapp": data.aceptaWhatsApp,
            }
    if data.entrega == "envio":
        delivery = {"type": "delivery", "address": parse_address(data.direccion)}
    else:
        delivery = {"type": "pickup", "branch_name": data.sucursalNombre}
    if data.fechaEntrega:
        delivery["scheduled_at"] = data.fechaEntrega
    body = {
        "payment_plan": "deposit" if data.modalidad == "anticipo" else "full",
        "items": [_item(data)],
        "customer": customer,
        "charge": {"method": "none"},
        "notes": data.notaInterna or "",
        "delivery": delivery,
    }
    if data.modalidad == "anticipo":
        body["deposit"] = {"type": "percent", "value": settings.deposit_percent()}
    return SaleCreateIn.model_validate(body)


@bp.route("/api/pedidos", methods=["GET"])
@login_required
def list_pedidos():
    """Libro de pedidos (arreglo, más recientes primero).

    Los pedidos de la tienda aparecen hasta que se pagan (anticipo o completo): antes
    no hay nada que preparar.
    """
    limit = int_arg("limit", 500, minimum=1, maximum=1000)
    orders = db.session.scalars(
        select(Pedido)
        .where(not_(unpaid_shop_order()))
        .options(*full_load())
        .order_by(Pedido.fechapedido.desc(), Pedido.ridpedido.desc())
        .limit(limit)
        .offset(int_arg("offset", 0))
    ).all()
    return jsonify([serialize_pedido(o) for o in orders])


@bp.route("/api/pedidos", methods=["POST"])
@limiter.limit("5 per minute;20 per hour", exempt_when=is_authenticated)
@idempotent
def post_pedido():
    """Checkout público (canal TiendaWeb) o Vendedor Express (con sesión)."""
    admin = is_authenticated()
    data = LegacyOrderIn.model_validate(json_object())
    if not admin:
        # Sin sesión no se eligen el folio ni la nota interna del taller.
        data = data.model_copy(update={"folio": None, "notaInterna": None})
    payload = _sale_input(data, admin=admin)
    if admin:
        channel = "PuntoVenta" if data.tipoVenta == "existencia" else "Express"
        if data.tipoVenta == "encargo":
            payload.items[0].made_to_order = True
        result = create_sale(payload, channel=channel, folio=data.folio)
    else:
        result = shop.create_shop_order(payload)
    order = get_order(result.order.ridpedido)
    body = serialize_pedido(order, show_amount_due=True)
    if not admin:
        body.update(public_contact(data))
    return jsonify(body), 201


@bp.route("/api/pedidos/<folio>/estado", methods=["PATCH"])
@limiter.limit("60 per minute")
@login_required
def patch_estado(folio: str):
    data = parse_body(LegacyStatusIn)
    order_id = _require_order(folio).ridpedido
    _, charge = set_order_status_and_charge_balance(
        order_id,
        _STATUS[data.estado],
        delivery_code=data.codigoEntrega,
        skip_code_reason=data.sinCodigoMotivo,
    )
    balance_charge = (
        None
        if charge is None
        else {"enviado": charge.sent, "monto": to_number(charge.amount), "mensaje": charge.message}
    )
    return jsonify(
        {"ok": True, "pedido": serialize_pedido(get_order(order_id)), "cobroSaldo": balance_charge}
    )


@bp.route("/api/pedidos/<folio>/liquidar", methods=["POST"])
@login_required
@idempotent
def post_liquidar(folio: str):
    """Registra el saldo como pago MANUAL: crea su fila en `pagos` (efectivo o
    transferencia). Un cobro CoDi solo se marca pagado con el aviso de pey."""
    data = LegacySettleIn.model_validate(json_object(optional=True))
    order = _require_order(folio)
    order_id = order.ridpedido
    payment_id = None
    if order.estadopedido == "Cancelado" or order.saldo > 0:
        _, payment, _ = charge_and_commit(
            order_id,
            method="manual",
            manual_method=_MANUAL[data.metodo],
            note=data.nota or "Saldo liquidado desde el panel (pago manual, no CoDi).",
        )
        payment_id = payment.ridpago
    return jsonify(
        {"ok": True, "paymentId": payment_id, "pedido": serialize_pedido(get_order(order_id))}
    )
