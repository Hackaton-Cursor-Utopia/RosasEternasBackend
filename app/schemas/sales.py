"""Entradas de ventas y cobros, y serializadores de salida.

El servidor **nunca** acepta un precio para un renglón de catálogo ni un total:
`expected_total` solo sirve para detectar que el precio cambió. Los campos
desconocidos se ignoran.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import AliasChoices, AwareDatetime, BaseModel, ConfigDict, Field, field_validator, model_validator

from ..money import quantize2, to_str
from ..security import mask_phone
from ..services.customers import is_walk_in
from ..services.payments import REVIEW_CODES
from ..services.sales import CHANNEL_CODES, derived_status
from ..timeutil import iso_z, utcnow
from .products import validate_image_url

PHONE_PATTERN = r"^[0-9]{10}$"


class _In(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)


class ExtraIn(_In):
    id: int | None = Field(default=None, ge=1, le=2_147_483_647)
    key: str | None = Field(default=None, max_length=60, validation_alias=AliasChoices("key", "clave"))
    qty: int | None = Field(default=None, ge=1, le=999)  # unidades totales; por omisión, las del renglón

    @model_validator(mode="after")
    def _id_o_clave(self):
        if self.id is None and not self.key:
            raise ValueError("Cada extra necesita id o key.")
        return self


class ExpressItemIn(_In):
    name: str = Field(min_length=1, max_length=150)
    # Precio unitario SIN IVA (el servidor calcula IVA y total). `unit_price` (con IVA) se
    # conserva por compatibilidad: se manda exactamente uno de los dos.
    unit_price_net: Decimal | None = None
    unit_price: Decimal | None = None
    save_to_inventory: bool = False
    # Foto opcional del ramo (la URL que devuelve POST /api/uploads/image); misma regla que la del producto.
    image_url: str | None = Field(default=None, max_length=500)

    @field_validator("image_url")
    @classmethod
    def _url_segura(cls, value: str | None) -> str | None:
        return validate_image_url(value or None)

    @model_validator(mode="after")
    def _un_precio(self):
        if (self.unit_price_net is None) == (self.unit_price is None):
            raise ValueError("El renglón express necesita exactamente uno: unit_price_net (sin IVA) o unit_price (con IVA).")
        return self


class CustomItemIn(_In):
    roses: int = Field(ge=1, le=500)
    name: str | None = Field(default=None, max_length=150)
    ribbon: int | str | None = None  # id o clave del catálogo Listones
    paper: int | str | None = None
    rose_color: int | str | None = None


class DedicationIn(_In):
    to: str | None = Field(default=None, max_length=100)
    from_name: str | None = Field(default=None, max_length=100, validation_alias=AliasChoices("from", "from_name"))
    message: str | None = Field(default=None, max_length=1000)


class SaleItemIn(_In):
    product_id: int | None = Field(default=None, ge=1, le=2_147_483_647)
    express: ExpressItemIn | None = None
    custom: CustomItemIn | None = None
    qty: int = Field(default=1, ge=1, le=99)
    made_to_order: bool = False
    description: str | None = Field(default=None, max_length=500)
    extras: list[ExtraIn] = Field(default_factory=list, max_length=20)
    dedication: DedicationIn | None = None

    @model_validator(mode="after")
    def _exactamente_uno(self):
        chosen = [x for x in (self.product_id, self.express, self.custom) if x is not None]
        if len(chosen) != 1:
            raise ValueError("Cada renglón necesita exactamente uno: product_id, express o custom.")
        return self


class ChargeIn(_In):
    method: Literal["qr", "push", "manual", "none"] = "qr"
    expiration_minutes: int | None = Field(default=None, ge=6, le=10080)
    phone: str | None = Field(default=None, max_length=20)
    manual_method: Literal["cash", "transfer"] | None = None
    note: str | None = Field(default=None, max_length=500)


class DepositIn(_In):
    type: Literal["percent", "amount"]
    value: Decimal


class CustomerIn(_In):
    name: str = Field(min_length=1, max_length=150)
    phone: str = Field(pattern=PHONE_PATTERN)
    email: str | None = Field(default=None, max_length=150)
    accepts_whatsapp: bool = False


class AddressIn(_In):
    street: str = Field(min_length=1, max_length=150)
    interior: str | None = Field(default=None, max_length=30)
    neighborhood: str = Field(min_length=1, max_length=100)
    borough: str | None = Field(default=None, max_length=100)
    postal_code: str = Field(pattern=r"^[0-9]{5}$")
    city: str | None = Field(default=None, max_length=60)
    references: str | None = Field(default=None, max_length=500)
    receiver_name: str | None = Field(default=None, max_length=150)
    receiver_phone: str | None = Field(default=None, pattern=PHONE_PATTERN)


class DeliveryIn(_In):
    type: Literal["pickup", "delivery"] = "pickup"
    branch_id: int | None = Field(default=None, ge=1, le=2_147_483_647)
    branch_name: str | None = Field(default=None, max_length=100)
    scheduled_at: AwareDatetime | None = None
    address: AddressIn | None = None

    @model_validator(mode="after")
    def _direccion(self):
        if self.type == "delivery" and self.address is None:
            raise ValueError("El envío a domicilio necesita 'address'.")
        return self


class SaleCreateIn(_In):
    payment_plan: Literal["full", "deposit"] = "full"
    deposit: DepositIn | None = None
    deposit_amount: Decimal | None = None
    items: list[SaleItemIn] = Field(min_length=1, max_length=50)
    customer: CustomerIn | None = None
    charge: ChargeIn = Field(default_factory=ChargeIn)
    expected_total: Decimal | None = None
    notes: str = Field(default="", max_length=1000)
    channel: Literal["pos", "express"] | None = None
    contact_origin: Literal["WhatsApp", "Facebook", "Presencial", "Web"] | None = None
    delivery: DeliveryIn | None = None
    # Venta de vitrina que se entrega al momento: al liquidarse pasa a "Listo" sola.
    immediate_delivery: bool = False

    @model_validator(mode="after")
    def _anticipo_necesita_cliente_y_monto(self):
        if self.payment_plan == "deposit":
            if self.deposit is None and self.deposit_amount is None:
                raise ValueError("payment_plan=deposit necesita 'deposit_amount' o 'deposit'.")
            if self.customer is None:
                raise ValueError("Un anticipo necesita 'customer' (nombre y teléfono).")
        elif self.deposit is not None or self.deposit_amount is not None:
            raise ValueError("Para cobrar un anticipo usa payment_plan=deposit.")
        return self


class PaymentCreateIn(_In):
    method: Literal["qr", "push", "manual"] = "qr"
    amount: Decimal | None = None  # omitido = saldo completo
    phone: str | None = Field(default=None, max_length=20)
    expiration_minutes: int | None = Field(default=None, ge=6, le=10080)
    manual_method: Literal["cash", "transfer"] | None = None
    note: str | None = Field(default=None, max_length=500)
    force_new: bool = False  # "reenviar": crear otro aunque haya uno igual pendiente


class CancelIn(_In):
    reason: str = Field(min_length=1, max_length=500)
    restock: bool | None = None


class ReviewIn(_In):
    decision: Literal["accept", "reject"]
    note: str | None = Field(default=None, max_length=500)


class SaleStatusIn(_In):
    status: Literal["pendiente", "taller", "listo", "envio", "entregado"]
    # Entregar un pedido de la tienda: el código del cliente o el motivo para omitirlo.
    delivery_code: str | None = Field(default=None, max_length=10)
    skip_code_reason: str | None = Field(default=None, min_length=5, max_length=300)


class PrintableQrIn(_In):
    product_id: int = Field(ge=1, le=2_147_483_647)
    force_new: bool = False


class AckIn(_In):
    ids: list[int] = Field(min_length=1, max_length=200)


# --- Salida ----------------------------------------------------------------------
_KINDS = {"Anticipo": "deposit", "Saldo": "balance", "Total": "full"}
_STATUSES = {"Pendiente": "pending", "Pagado": "paid", "Vencido": "expired", "Cancelado": "cancelled"}
_METHODS = {"QR": "codi_qr", "Push": "codi_push", "QRImprimible": "printed_qr", "Manual": "manual"}


def _rate(value) -> str:
    return format(Decimal(str(value)).normalize(), "f")


def visible_qr(payment) -> str | None:
    """El qrString solo se entrega mientras el cobro se pueda pagar."""
    if payment.estado != "Pendiente" or (payment.venceen and payment.venceen <= utcnow()):
        return None
    return payment.qrstring


def serialize_payment(payment) -> dict | None:
    if payment is None:
        return None
    manual = payment.canalcobro == "Manual"
    return {
        "id": payment.ridpago,
        "sale_id": payment.ridpedido,
        "kind": _KINDS[payment.tipopago],
        "method": _METHODS[payment.canalcobro],
        "manual_method": {"Efectivo": "cash", "Transferencia": "transfer"}.get(payment.metodopago)
        if manual
        else None,
        "status": _STATUSES[payment.estado],
        "amount": to_str(payment.monto),
        "amount_received": to_str(payment.montorecibido),
        "concept": payment.concepto,
        "num_ref": str(payment.ridpedido),
        "codi_qr_id": payment.codiqrid if payment.canalcobro == "QR" else None,
        "qr_string": visible_qr(payment),
        "push_phone_masked": mask_phone(payment.telefonopush),
        "expires_at": iso_z(payment.venceen),
        "pey_transaction_id": payment.peytransactionid,
        "tracking_key": payment.trackingkey,
        "paid_at": iso_z(payment.pagadoen),
        "created_at": iso_z(payment.fechapago),
        "counted": payment.cuenta,
        "review_reason": REVIEW_CODES.get(payment.motivorevision),
        "review_resolution": {"Aceptado": "accepted", "Rechazado": "rejected"}.get(payment.resolucionrevision),
        "note": payment.nota,
    }


def line_image(item) -> str | None:
    """Foto del renglón: la propia (venta express) o, si no, la del producto."""
    if item.imagenurl:
        return item.imagenurl
    return item.producto.imageurl if item.producto is not None else None


def serialize_sale_item(item) -> dict:
    personalization = item.personalizacion
    dedication = item.dedicatoria
    return {
        "id": item.riddetalle,
        "product_id": item.ridproducto,
        "name": item.nombreproducto,
        "description": item.descripcion,
        "qty": item.cantidad,
        "from_stock": item.desdeinventario,
        "stock_taken": item.cantidadapartada,
        "unit_price_net": to_str(item.preciounitario),
        "tax_rate": _rate(item.tasaiva),
        "unit_price": to_str(quantize2(item.total / item.cantidad)),
        "line_subtotal": to_str(item.subtotal),
        "line_tax": to_str(item.iva),
        "line_total": to_str(item.total),
        "personalization": None
        if personalization is None
        else {
            "roses": personalization.cantidadrosas,
            "price_per_rose": to_str(personalization.precioporrosa),
            "rose_color_id": personalization.ridatributorosa,
            "ribbon_id": personalization.ridatributoliston,
            "paper_id": personalization.ridatributopapel,
        },
        "extras": [
            {
                "id": extra.riddescriptivoextra,
                "name": extra.item.nombreitem,
                "qty": extra.cantidad,
                "unit_price_net": to_str(extra.preciounitario),
            }
            for extra in item.extras
        ],
        "dedication": None
        if dedication is None
        else {"to": dedication.para, "from": dedication.departede, "message": dedication.mensaje},
        "image_url": line_image(item),
    }


def serialize_sale_customer(order) -> dict:
    customer = order.cliente
    return {
        "id": customer.ridsujeto,
        "name": customer.nombrecompleto,
        "phone": customer.telefono,
        "walk_in": is_walk_in(customer),
    }


def _base_sale(order, payments) -> dict:
    return {
        "id": order.ridpedido,
        "folio": order.folio,
        "channel": CHANNEL_CODES[order.canal],
        "status": derived_status(order, payments),
        "order_status": order.estadopedido,
        "immediate_delivery": order.entregainmediata,
        "payment_status": order.estadopago,
        "needs_review": order.estadopago == "revisar",
        "payment_plan": "deposit" if order.modalidadpago == "Anticipo" else "full",
        "total": to_str(order.total),
        "tax_total": to_str(order.iva),
        "amount_paid": to_str(order.montopagado),
        "balance": to_str(order.saldo),
        "customer": serialize_sale_customer(order),
        "created_at": iso_z(order.fechapedido),
        "settled_at": iso_z(order.liquidadoen),
    }


def serialize_sale_summary(order) -> dict:
    payments = list(order.pagos)
    paid_dates = [p.pagadoen for p in payments if p.cuenta and p.pagadoen]
    data = _base_sale(order, payments)
    data["items_summary"] = ", ".join(
        d.nombreproducto + (f" x{d.cantidad}" if d.cantidad > 1 else "") for d in order.detalles
    )
    data["items"] = [
        {"name": d.nombreproducto, "qty": d.cantidad, "line_total": to_str(d.total)} for d in order.detalles
    ]
    data["last_payment_at"] = iso_z(max(paid_dates)) if paid_dates else None
    return data


def serialize_sale(order) -> dict:
    payments = list(order.pagos)
    data = _base_sale(order, payments)
    deposit = next((p for p in payments if p.tipopago == "Anticipo"), None)
    envio = order.envio
    branch = order.sucursal_recoger
    data.update(
        {
            "deposit_amount": to_str(deposit.monto) if deposit else None,
            "subtotal": to_str(order.subtotal),
            "extras_total": to_str(order.costoextras),
            "shipping_cost": to_str(order.costoenvio),
            "items": [serialize_sale_item(item) for item in order.detalles],
            "payments": [serialize_payment(payment) for payment in payments],
            "delivery": {
                "type": "delivery" if order.tipoentrega == "Envio" else "pickup",
                "branch": None if branch is None else {"id": branch.ridsucursal, "name": branch.nombre},
                "scheduled_at": iso_z(order.fechaentregaprogramada),
                "address": None
                if envio is None
                else {
                    "street": envio.callenumero,
                    "interior": envio.interior,
                    "neighborhood": envio.colonia,
                    "borough": envio.alcaldia,
                    "postal_code": envio.codigopostal,
                    "city": envio.ciudad,
                    "references": envio.referencias,
                    "receiver_name": envio.nombrereceptor,
                    "receiver_phone": envio.telefonoreceptor,
                },
            },
            "contact_origin": order.origencontacto,
            "notes": order.notainterna,
            "stock_committed_at": iso_z(order.stockapartadoen),
            "cancelled_at": iso_z(order.canceladoen),
            "cancel_reason": order.motivocancelacion,
            "updated_at": iso_z(order.actualizadoen),
        }
    )
    return data


def serialize_printable_qr(qr) -> dict:
    return {
        "id": qr.ridqrimprimible,
        "product_id": qr.ridproducto,
        "product_name": qr.producto.nombreramo,
        "product_sku": qr.producto.sku,
        "product_image_url": qr.producto.imageurl,
        "amount": to_str(qr.monto),
        "num_ref": str(qr.numref),
        "codi_qr_id": qr.codiqrid,
        "qr_string": qr.qrstring,
        "is_active": qr.activo,
        "created_at": iso_z(qr.creadoen),
    }


def serialize_alert(alert) -> dict:
    from ..services.alerts import KIND_CODES

    return {
        "id": alert.ridalerta,
        "kind": KIND_CODES[alert.tipoalerta],
        "sale_id": alert.ridpedido,
        "folio": alert.pedido.folio if alert.pedido else None,
        "payment_id": alert.ridpago,
        "amount": to_str(alert.monto),
        "title": alert.titulo,
        "message": alert.mensaje,
        "created_at": iso_z(alert.creadaen),
        "acknowledged_at": iso_z(alert.leidaen),
    }
