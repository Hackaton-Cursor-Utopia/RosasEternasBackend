"""Contrato heredado del front actual (`Frontend/src/lib/ordersStorage.ts`,
`PedidoGuardado`). Se traduce al modelo v2.3; los montos que mande el
navegador (`total`, `pagadoHoy`, `saldoRestante`, `estadoPago`) se IGNORAN.
"""

from __future__ import annotations

import re
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field

from ..extensions import db
from ..models import CatalogoDescriptivo
from ..money import ZERO, quantize2, to_number
from ..services import customers
from ..services.shop import next_amount
from ..timeutil import fecha_corta, iso_z, to_local


class LegacyOrderIn(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    folio: str | None = Field(default=None, max_length=20)
    clienteNombre: str | None = Field(default=None, max_length=150)
    clienteTelefono: str | None = Field(default=None, max_length=20)
    clienteCorreo: str | None = Field(default=None, max_length=150)
    aceptaWhatsApp: bool = False
    productoId: int | str | None = None
    productoNombre: str = Field(min_length=1, max_length=150)
    productoPiezas: int | None = Field(default=None, ge=0, le=10_000)
    cantidad: int = Field(default=1, ge=1, le=99)
    extras: list[str] = Field(default_factory=list, max_length=20)  # claves del catálogo Extras
    colorRosas: str | None = Field(default=None, max_length=150)
    colorPapel: str | None = Field(default=None, max_length=150)
    colorMono: str | None = Field(default=None, max_length=150)
    entrega: str = Field(default="recoger", pattern="^(envio|recoger)$")
    direccion: str | None = Field(default=None, max_length=600)
    sucursalNombre: str | None = Field(default=None, max_length=100)
    modalidad: str = Field(default="completo", pattern="^(completo|anticipo)$")
    tipoVenta: str | None = Field(default=None, pattern="^(existencia|encargo)$")
    notaInterna: str | None = Field(default=None, max_length=1000)
    dedicatoriaPara: str | None = Field(default=None, max_length=100)
    dedicatoriaDe: str | None = Field(default=None, max_length=100)
    dedicatoriaMensaje: str | None = Field(default=None, max_length=1000)
    fechaEntrega: str | None = Field(default=None, max_length=40)  # ISO 8601 con zona: inicio del bloque


class LegacyStatusIn(BaseModel):
    estado: str = Field(pattern="^(taller|listo|envio|entregado)$")
    codigoEntrega: str | None = Field(default=None, max_length=10)
    sinCodigoMotivo: str | None = Field(default=None, min_length=5, max_length=300)


class LegacySettleIn(BaseModel):
    metodo: str = Field(default="efectivo", pattern="^(efectivo|transferencia)$")
    nota: str | None = Field(default=None, max_length=500)


class LegacyPushIn(BaseModel):
    folio: str = Field(min_length=1, max_length=20)
    telefono: str = Field(min_length=1, max_length=20)
    monto: Decimal | None = None  # solo se respeta con sesión iniciada


class LegacyQrIn(BaseModel):
    folio: str = Field(min_length=1, max_length=20)
    monto: Decimal | None = None
    concepto: str | None = None  # se ignora: el concepto lo fija el servidor


_ADDRESS_RE = re.compile(
    r"^(?P<street>.*?),\s*Col\.\s*(?P<neighborhood>.*?),\s*C\.P\.\s*(?P<postal>[0-9]{5})\.?\s*"
    r"(?:Ref:\s*(?P<references>.*))?$",
    re.DOTALL,
)
PENDING_ADDRESS = "Por confirmar"


def parse_address(text: str | None) -> dict:
    """El front manda la dirección en un solo texto; se separa cuando se puede."""
    text = (text or "").strip()
    match = _ADDRESS_RE.match(text)
    if match:
        parts = {k: (v or "").strip() for k, v in match.groupdict().items()}
        return {
            "street": parts["street"][:150] or PENDING_ADDRESS,
            "neighborhood": parts["neighborhood"][:100] or PENDING_ADDRESS,
            "postal_code": parts["postal"],
            "references": parts["references"][:500] or None,
        }
    return {
        "street": text[:150] or PENDING_ADDRESS,
        "neighborhood": PENDING_ADDRESS,
        "postal_code": "00000",
        "references": text[:500] if len(text) > 150 else None,
    }


_COLOR_LABELS = (("colorRosas", "Rosas"), ("colorPapel", "Papel"), ("colorMono", "Moño"))
_SEPARATOR = " · "


def colors_description(data: LegacyOrderIn) -> str | None:
    """Los colores (incluido el bicolor, sin columnas propias) van como texto."""
    parts = [f"{label}: {getattr(data, field)}" for field, label in _COLOR_LABELS if getattr(data, field)]
    return _SEPARATOR.join(parts)[:500] or None


def _colors_from_description(text: str | None) -> dict:
    found = {}
    for part in (text or "").split(_SEPARATOR):
        label, _, value = part.partition(": ")
        for field, name in _COLOR_LABELS:
            if label == name and value:
                found[field] = value
    return found


_STATES = {
    "Pendiente": "taller",
    "Taller": "taller",
    "Listo": "listo",
    "EnRuta": "envio",
    "Entregado": "entregado",
    "Cancelado": "taller",
}
_PAYMENT_STATES = {"paid": "pagado", "revisar": "verificando"}


def public_contact(data: LegacyOrderIn) -> dict:
    """Para quien no tiene sesión: solo lo que él mismo mandó. El teléfono puede
    pertenecer a otro cliente, así que nada de lo guardado se devuelve."""
    phone = customers.normalize_phone(data.clienteTelefono)
    return {
        "clienteNombre": data.clienteNombre or "",
        "clienteTelefono": f"52{phone}" if phone else "",
        "clienteCorreo": data.clienteCorreo or None,
        "notaInterna": "",
    }


_CANALES = {"TiendaWeb": "tienda", "PuntoVenta": "mostrador", "Express": "express"}
_BICOLOR = re.compile(r"\s*\(bicolor\)\s*$", re.IGNORECASE)


def _split_bicolor(text: str | None) -> tuple[str | None, str | None]:
    """"Rojo + Blanco (Bicolor)" -> ("Rojo", "Blanco")."""
    if not text:
        return None, None
    first, _, second = _BICOLOR.sub("", text).partition(" + ")
    return first.strip() or None, second.strip() or None


def _catalog_name(item_id: int | None) -> str | None:
    item = db.session.get(CatalogoDescriptivo, item_id) if item_id else None
    return item.nombreitem if item else None


def _line(detail) -> dict:
    custom = detail.personalizacion
    colors = _colors_from_description(detail.descripcion)
    rose_1, rose_2 = _split_bicolor(colors.get("colorRosas"))
    paper_1, paper_2 = _split_bicolor(colors.get("colorPapel"))
    ribbon = colors.get("colorMono")
    pieces = None
    if custom is not None:
        pieces = custom.cantidadrosas
        rose_1 = rose_1 or _catalog_name(custom.ridatributorosa)
        paper_1 = paper_1 or _catalog_name(custom.ridatributopapel)
        ribbon = ribbon or _catalog_name(custom.ridatributoliston)
    elif detail.producto is not None:
        pieces = detail.producto.cantidadrosas or None
    unit = quantize2(detail.total / detail.cantidad) if detail.cantidad else detail.total
    return {
        "nombre": detail.nombreproducto,
        "cantidad": detail.cantidad,
        "piezas": pieces,
        "precioUnitario": to_number(unit),
        "total": to_number(detail.total),
        "personalizado": custom is not None,
        "colorRosas": rose_1,
        "colorRosas2": rose_2,
        "colorPapel": paper_1,
        "colorPapel2": paper_2,
        "colorMono": ribbon,
        "extras": [e.item.nombreitem for e in detail.extras],
        "imagenUrl": detail.producto.imageurl if detail.producto is not None else None,
    }


def _address_detail(envio) -> dict | None:
    if envio is None:
        return None
    return {
        "calle": envio.callenumero,
        "interior": envio.interior,
        "colonia": envio.colonia,
        "alcaldia": envio.alcaldia,
        "cp": envio.codigopostal,
        "referencias": envio.referencias,
        "recibe": envio.nombrereceptor,
        "telRecibe": envio.telefonoreceptor,
    }


def serialize_pedido(order, *, show_amount_due: bool = False) -> dict:
    """`show_amount_due`: para quien acaba de crear el pedido, `pagadoHoy` es lo
    que le toca pagar (así lo usa PaymentModal). En listados es lo ya pagado."""
    detail = order.detalles[0] if order.detalles else None
    name = detail.nombreproducto if detail else ""
    if len(order.detalles) > 1:
        name = f"{name} y {len(order.detalles) - 1} más"
    pieces = 0
    if detail is not None:
        if detail.personalizacion is not None:
            pieces = detail.personalizacion.cantidadrosas
        elif detail.producto is not None:
            pieces = detail.producto.cantidadrosas
    envio = order.envio
    branch = order.sucursal_recoger
    if envio is not None:
        address = envio.callenumero
        if envio.colonia != PENDING_ADDRESS:
            address += f", Col. {envio.colonia}, C.P. {envio.codigopostal}, {envio.ciudad}"
        if envio.referencias:
            address += f" (Ref: {envio.referencias})"
    else:
        address = branch.direccion if branch else None

    cancelled = order.estadopedido == "Cancelado"
    due = ZERO if cancelled or order.saldo <= 0 else next_amount(order)
    paid_today = order.montopagado
    if show_amount_due and order.montopagado <= 0:
        paid_today = due
    customer = order.cliente
    dedication = detail.dedicatoria if detail else None
    data = {
        "id": str(order.ridpedido),
        "folio": order.folio,
        "fecha": fecha_corta(order.fechapedido),
        "clienteNombre": customer.nombrecompleto,
        "clienteTelefono": f"52{customer.telefono}" if customer.telefono else "",
        "clienteCorreo": customer.email,
        "productoNombre": name,
        "productoPiezas": pieces,
        "entrega": "envio" if order.tipoentrega == "Envio" else "recoger",
        "direccion": address,
        "sucursalNombre": branch.nombre if branch else None,
        "modalidad": "anticipo" if order.modalidadpago == "Anticipo" else "completo",
        "total": to_number(order.total),
        "pagadoHoy": to_number(paid_today),
        "saldoRestante": to_number(order.total - paid_today),
        "montoPagado": to_number(order.montopagado),
        "montoPorPagar": to_number(due),
        "estado": _STATES[order.estadopedido],
        "referencia": f"HBE-{order.folio.removeprefix('DE-')}",
        "estadoPago": _PAYMENT_STATES.get(order.estadopago, "pendiente"),
        "fechaPago": to_local(order.liquidadoen).strftime("%H:%M") if order.liquidadoen else None,
        "tipoVenta": {"PuntoVenta": "existencia", "Express": "encargo"}.get(order.canal),
        "notaInterna": order.notainterna or "",
        "dedicatoriaPara": dedication.para if dedication else None,
        "dedicatoriaDe": dedication.departede if dedication else None,
        "dedicatoriaMensaje": dedication.mensaje if dedication else None,
        "activo": not cancelled,
        "canal": _CANALES.get(order.canal),
        "entregaProgramada": iso_z(order.fechaentregaprogramada),
        "requiereCodigoEntrega": order.canal == "TiendaWeb" and order.estadopedido not in ("Entregado", "Cancelado"),
        "direccionDetalle": _address_detail(envio),
        "lineas": [_line(d) for d in order.detalles],
    }
    data.update(_colors_from_description(detail.descripcion if detail else None))
    return data
