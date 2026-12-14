"""Ventas: crear (D7), consultar con filtros, cancelar y estado operativo."""

from __future__ import annotations

import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal

from flask import current_app
from sqlalchemy import and_, exists, func, not_, or_, select
from sqlalchemy.orm import selectinload

from ..errors import AppError
from ..extensions import db
from ..integrations import pey_client
from ..models import (
    Dedicatoria,
    DetalleExtra,
    DetallePedido,
    DetallePersonalizacion,
    Envio,
    Pago,
    Pedido,
    Producto,
    Sucursal,
    Sujeto,
)
from ..money import ZERO, D, positive_money, quantize2, to_str
from ..timeutil import local_day_range, to_local, utcnow
from . import catalog, customers, delivery as delivery_slots, push_attempts, settings
from .alerts import PAYMENT_REVIEW, create_alert
from .charges import charge_and_commit, create_charge
from .ledger import append_note, lock_order, order_payments, recompute_order
from .pricing import (
    DEFAULT_TAX_RATE,
    LineIn,
    PricingError,
    calc_totals,
    net_price,
    split_deposit,
    tariff_for,
)
from .stock import release_stock

# Un segundo envío idéntico con notificación dentro de este plazo no crea otra venta.
DOUBLE_SUBMIT_WINDOW = timedelta(seconds=60)

FOLIO_RE = re.compile(r"^[A-Z0-9][A-Z0-9-]{3,19}$")
_FOLIO_ALPHABET = "23456789ABCDEFGHJKLMNPQRSTUVWXYZ"
DEFAULT_BRANCH_NAME = "Mostrador"

CHANNEL_CODES = {"TiendaWeb": "shop", "PuntoVenta": "pos", "Express": "express"}
CHANNEL_VALUES = {code: value for value, code in CHANNEL_CODES.items()}


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_folio(requested: str | None = None) -> str:
    """Usa el folio que propone el front si es válido y está libre; si no, genera uno."""
    if requested:
        candidate = requested.strip().lstrip("#").upper()
        if FOLIO_RE.match(candidate):
            if db.session.scalar(select(Pedido.ridpedido).where(Pedido.folio == candidate)) is not None:
                raise AppError("Ya existe un pedido con ese folio.", code="CONFLICT")
            return candidate
    stamp = to_local(utcnow()).strftime("%y%m%d")
    for _ in range(20):
        candidate = f"DE-{stamp}-" + "".join(secrets.choice(_FOLIO_ALPHABET) for _ in range(5))
        if db.session.scalar(select(Pedido.ridpedido).where(Pedido.folio == candidate)) is None:
            return candidate
    raise AppError("No se pudo generar un folio. Intenta de nuevo.", code="CONFLICT")


def default_branch() -> Sucursal:
    """Sucursal para pedidos de recoger (CHECK ck_pedidos_sucursal_recoger)."""
    branch = db.session.scalars(
        select(Sucursal)
        .where(Sucursal.activo.is_(True))
        .order_by(Sucursal.puntorecoleccion.desc(), Sucursal.ridsucursal)
    ).first()
    if branch is None:
        # Base sin sucursales: se crea un mostrador, que no se ofrece como punto de recolección.
        branch = Sucursal(nombre=DEFAULT_BRANCH_NAME, direccion="Por definir", puntorecoleccion=False)
        db.session.add(branch)
        db.session.flush()
    return branch


def resolve_branch(ref) -> Sucursal:
    """Por id, o por nombre (el front manda "Local Dulce Eternidad (UPIICSA)"; un nombre desconocido o viejo cae en la sucursal por defecto)."""
    if isinstance(ref, int):
        branch = db.session.get(Sucursal, ref)
        if branch is None or not branch.activo:
            raise AppError("La sucursal no existe.", details={"fields": {"delivery.branch_id": "No existe"}})
        return branch
    if ref:
        name = str(ref).strip()
        branch = db.session.scalars(
            select(Sucursal).where(
                Sucursal.activo.is_(True), func.lower(Sucursal.nombre) == name.lower()
            )
        ).first()
        if branch is not None:
            return branch
    return default_branch()


# --- Resolución de renglones ----------------------------------------------------
@dataclass
class _Extra:
    item_id: int
    key: str
    name: str
    qty: int
    line: LineIn


@dataclass
class _Line:
    line: LineIn
    name: str
    description: str | None
    product: Producto | None
    from_stock: bool
    personalization: dict | None
    extras: list[_Extra]
    dedication: object | None
    image_url: str | None = None


def _resolve_extras(item) -> list[_Extra]:
    extras: list[_Extra] = []
    for extra in item.extras or []:
        option = catalog.require_item(catalog.EXTRAS, extra.id if extra.id is not None else extra.key)
        qty = extra.qty or item.qty
        extras.append(
            _Extra(
                item_id=option.riddescriptivo,
                key=option.clave,
                name=option.nombreitem,
                qty=qty,
                line=LineIn(qty=qty, tax_rate=DEFAULT_TAX_RATE, unit_net=option.precioextra),
            )
        )
    return extras


def _attribute(catalog_name: str, ref) -> int | None:
    if ref in (None, ""):
        return None
    return catalog.require_item(catalog_name, ref).riddescriptivo


def _resolve_line(item) -> _Line:
    extras = _resolve_extras(item)
    if item.product_id is not None:
        product = db.session.get(Producto, item.product_id)
        if product is None or not product.activo:
            raise AppError(
                f"El producto {item.product_id} no existe o está inactivo.",
                code="NOT_FOUND",
                details={"product_id": item.product_id},
            )
        return _Line(
            line=LineIn(qty=item.qty, tax_rate=product.tasaiva, unit_net=product.preciosiniva),
            name=product.nombreramo,
            description=item.description,
            product=product,
            from_stock=not item.made_to_order,
            personalization=None,
            extras=extras,
            dedication=item.dedication,
        )

    if item.express is not None:
        if item.express.unit_price_net is not None:
            unit_net = positive_money(item.express.unit_price_net)
            line_in = LineIn(qty=item.qty, tax_rate=DEFAULT_TAX_RATE, unit_net=unit_net)
        else:  # compatibilidad: precio final con IVA
            unit_gross = positive_money(item.express.unit_price)
            unit_net = net_price(unit_gross, DEFAULT_TAX_RATE)
            line_in = LineIn(qty=item.qty, tax_rate=DEFAULT_TAX_RATE, unit_gross=unit_gross)
        product = None
        if item.express.save_to_inventory:
            from .products import _new_sku

            product = Producto(
                sku=_new_sku(),
                nombreramo=item.express.name,
                preciosiniva=unit_net,
                tasaiva=DEFAULT_TAX_RATE,
                stock=0,  # es un encargo
                imageurl=item.express.image_url,
                activo=True,
            )
            db.session.add(product)
            db.session.flush()
        return _Line(
            line=line_in,
            name=item.express.name,
            description=item.description,
            product=product,
            from_stock=False,
            personalization=None,
            extras=extras,
            dedication=item.dedication,
            image_url=item.express.image_url,
        )

    custom = item.custom
    per_rose = tariff_for(custom.roses, catalog.tariff_tiers())
    return _Line(
        line=LineIn(qty=item.qty, tax_rate=DEFAULT_TAX_RATE, unit_net=quantize2(per_rose * custom.roses)),
        name=custom.name or f"Ramo personalizado {custom.roses} rosas",
        description=item.description,
        product=None,
        from_stock=False,
        personalization={
            "cantidadrosas": custom.roses,
            "precioporrosa": per_rose,
            "ridatributorosa": _attribute(catalog.ROSE_COLORS, custom.rose_color),
            "ridatributoliston": _attribute(catalog.RIBBONS, custom.ribbon),
            "ridatributopapel": _attribute(catalog.PAPERS, custom.paper),
        },
        extras=extras,
        dedication=item.dedication,
    )


def _check_stock(lines: list[_Line]) -> None:
    requested: dict[int, int] = {}
    products: dict[int, Producto] = {}
    for line in lines:
        if line.from_stock and line.product is not None:
            requested[line.product.ridproducto] = requested.get(line.product.ridproducto, 0) + line.line.qty
            products[line.product.ridproducto] = line.product
    for product_id, qty in requested.items():
        product = products[product_id]
        if product.stock < qty:
            raise AppError(
                f"No hay suficiente stock de {product.nombreramo} (quedan {product.stock}).",
                code="OUT_OF_STOCK",
                details={"product_id": product_id, "available": product.stock, "requested": qty},
            )


@dataclass
class Quote:
    lines: list[_Line]
    line_totals: tuple
    subtotal: Decimal
    extras_subtotal: Decimal
    tax: Decimal
    shipping: Decimal
    total: Decimal

    def as_dict(self) -> dict:
        return {
            "subtotal": to_str(self.subtotal),
            "extras_total": to_str(self.extras_subtotal),
            "shipping_cost": to_str(self.shipping),
            "tax_total": to_str(self.tax),
            "total": to_str(self.total),
        }


def quote(items, *, ship: bool) -> Quote:
    """Recalcula todo desde la base. Nunca usa un precio del cliente para catálogo.

    total = subtotal (renglones sin IVA) + extras (sin IVA) + IVA + envío.
    """
    try:
        lines = [_resolve_line(item) for item in items]
        main = calc_totals([line.line for line in lines])
        extra_lines = [extra.line for line in lines for extra in line.extras]
        extras = calc_totals(extra_lines) if extra_lines else None
    except PricingError as exc:
        raise AppError(str(exc)) from exc
    extras_subtotal = extras.subtotal if extras else ZERO
    tax = quantize2(main.tax_total + (extras.tax_total if extras else ZERO))
    shipping = settings.shipping_cost() if ship else ZERO
    total = quantize2(main.subtotal + extras_subtotal + tax + shipping)
    if total <= 0:
        raise AppError("El total de la venta debe ser mayor que cero.")
    return Quote(lines, main.lines, main.subtotal, extras_subtotal, tax, shipping, total)


def quote_preview(items, *, ship: bool) -> dict:
    """Desglose de lo que costaría una venta, sin crear nada (no valida stock)."""
    # Una cotización nunca guarda en inventario un renglón express.
    for item in items:
        express = getattr(item, "express", None)
        if express is not None:
            express.save_to_inventory = False
    calculated = quote(items, ship=ship)
    rows = []
    for spec, totals in zip(calculated.lines, calculated.line_totals):
        extras = []
        for extra in spec.extras:
            extra_total = calc_totals([extra.line]).total
            extras.append(
                {"key": extra.key, "name": extra.name, "qty": extra.qty, "line_total": to_str(extra_total)}
            )
        rows.append(
            {
                "name": spec.name,
                "qty": spec.line.qty,
                "unit_price": to_str(totals.unit_gross),
                "line_total": to_str(totals.line_total),
                "extras": extras,
            }
        )
    return {"items": rows, **calculated.as_dict()}


def deposit_preview(total: Decimal, percent: Decimal) -> Decimal | None:
    try:
        return split_deposit(total, percent=percent)
    except PricingError:  # total tan chico que no admite anticipo
        return None


@dataclass
class CreateSaleResult:
    order: Pedido
    payment: Pago | None
    token: str | None
    duplicate: bool = False  # doble envío: se devuelve la venta ya creada


class _DoubleSubmit(Exception):
    def __init__(self, order_id: int, payment_id: int) -> None:
        super().__init__(order_id)
        self.order_id = order_id
        self.payment_id = payment_id


def _request_fingerprint(data, channel: str, origin: str | None) -> str:
    """Huella de la petición completa: solo un envío idéntico, por el mismo canal,
    cuenta como repetido."""
    content = {"canal": channel, "origen": origin, "venta": data.model_dump(mode="json")}
    return hashlib.sha256(json.dumps(content, sort_keys=True).encode("utf-8")).hexdigest()


def _recent_identical_push(phone: str, fingerprint: str, total: Decimal) -> tuple[int, int] | None:
    """Venta creada hace poco por esta misma petición y con su notificación pendiente."""
    for order_id in push_attempts.recent_sent_orders(phone, fingerprint, DOUBLE_SUBMIT_WINDOW):
        payment_id = db.session.scalar(
            select(Pago.ridpago)
            .join(Pedido, Pedido.ridpedido == Pago.ridpedido)
            .where(
                Pago.ridpedido == order_id,
                Pago.canalcobro == "Push",
                Pago.telefonopush == phone,
                Pago.estado == "Pendiente",
                Pedido.total == total,
                Pedido.estadopedido != "Cancelado",
            )
        )
        if payment_id is not None:
            return order_id, payment_id
    return None


def create_sale(
    data,
    *,
    channel: str | None = None,
    origin: str | None = None,
    overwrite_customer: bool = True,
    folio: str | None = None,
    description_override: str | None = None,
) -> CreateSaleResult:
    """D7: el pedido y la llamada a pey quedan en la misma transacción; si algo
    falla se deshace todo y no queda ninguna venta huérfana."""
    try:
        result = _create_sale(
            data,
            channel=channel,
            origin=origin,
            overwrite_customer=overwrite_customer,
            folio=folio,
        )
        db.session.commit()
    except _DoubleSubmit as repeated:
        db.session.rollback()
        return CreateSaleResult(
            order=db.session.get(Pedido, repeated.order_id),
            payment=db.session.get(Pago, repeated.payment_id),
            token=None,
            duplicate=True,
        )
    except Exception:
        db.session.rollback()
        raise
    return result


def _create_sale(data, *, channel, origin, overwrite_customer, folio) -> CreateSaleResult:
    delivery = data.delivery
    ship = delivery is not None and delivery.type == "delivery"
    push_phone = None
    if data.charge.method == "push":
        push_phone = customers.normalize_phone(
            data.charge.phone or (data.customer.phone if data.customer else None)
        )
        if push_phone:  # dos envíos simultáneos de la misma venta entran de uno en uno
            push_attempts.lock_phone(db.session, push_attempts.LOCK_DOUBLE_SUBMIT, push_phone)
    calculated = quote(data.items, ship=ship)

    if data.expected_total is not None:
        expected = quantize2(D(data.expected_total))
        if expected != calculated.total:
            raise AppError(
                f"El precio cambió (antes ${expected}, ahora ${calculated.total}).",
                code="PRICE_CHANGED",
                details={"totals": calculated.as_dict()},
            )
    _check_stock(calculated.lines)

    if data.customer is not None:
        customer = customers.get_or_create_by_phone(
            name=data.customer.name,
            phone=data.customer.phone,
            email=data.customer.email,
            accepts_whatsapp=data.customer.accepts_whatsapp,
            overwrite=overwrite_customer,
        )
    else:
        customer = customers.walk_in_customer()

    deposit_amount = None
    if data.immediate_delivery and data.payment_plan == "deposit" and channel != "TiendaWeb":
        raise AppError(
            "Si se lo lleva ahora, el pago es completo.",
            code="VALIDATION_ERROR",
            details={"fields": {"payment_plan": "Debe ser completo"}},
        )
    if data.payment_plan == "deposit":
        try:
            if data.deposit_amount is not None:
                deposit_amount = split_deposit(calculated.total, amount=D(data.deposit_amount))
            elif data.deposit is not None and data.deposit.type == "amount":
                deposit_amount = split_deposit(calculated.total, amount=D(data.deposit.value))
            else:
                percent = D(data.deposit.value) if data.deposit else settings.deposit_percent()
                deposit_amount = split_deposit(calculated.total, percent=percent)
        except PricingError as exc:
            raise AppError(str(exc), details={"fields": {"deposit_amount": "Fuera de rango"}}) from exc

    notes = data.notes or None
    if not overwrite_customer and data.customer is not None:
        # Pedido web: se deja claro qué escribió quien compra, sin tocar al cliente.
        parts = []
        if customer.nombrecompleto != data.customer.name:
            parts.append(f"Nombre capturado en la web: {data.customer.name}.")
        if data.notes:
            parts.append(f"Nota del cliente: {data.notes}")
        notes = " ".join(parts) or None

    if channel is None:
        if data.channel is not None:
            channel = CHANNEL_VALUES[data.channel]
        else:
            channel = "Express" if any(i.express is not None for i in data.items) else "PuntoVenta"

    fingerprint = None
    if push_phone:
        fingerprint = _request_fingerprint(data, channel, origin)
        repeated = _recent_identical_push(push_phone, fingerprint, calculated.total)
        if repeated:
            raise _DoubleSubmit(*repeated)

    # Horario de entrega: la tienda lo exige; el panel lo admite opcional.
    delivery_slots.check_slot(
        delivery.scheduled_at if delivery else None,
        shop=channel == "TiendaWeb",
        made_to_order=any(not line.from_stock for line in calculated.lines),
    )

    branch = None
    if not ship:
        branch = resolve_branch((delivery.branch_id or delivery.branch_name) if delivery else None)

    token = secrets.token_urlsafe(24)
    order = Pedido(
        folio=new_folio(folio),
        tokenseguimiento=hash_token(token),
        ridsujeto=customer.ridsujeto,
        canal=channel,
        origencontacto=origin or data.contact_origin,
        tipoentrega="Envio" if ship else "Recoger",
        ridsucursalrecoger=branch.ridsucursal if branch else None,
        fechaentregaprogramada=delivery.scheduled_at if delivery else None,
        estadopedido="Pendiente",
        modalidadpago="Anticipo" if data.payment_plan == "deposit" else "Completo",
        subtotal=calculated.subtotal,
        iva=calculated.tax,
        costoenvio=calculated.shipping,
        costoextras=calculated.extras_subtotal,
        total=calculated.total,
        montopagado=ZERO,
        saldo=calculated.total,
        estadopago="pending",
        notainterna=notes,
        entregainmediata=bool(data.immediate_delivery) and channel != "TiendaWeb",
    )
    order.cliente = customer
    db.session.add(order)
    db.session.flush()  # D7: hace falta ridpedido (numRef) antes de llamar a pey

    for spec, totals in zip(calculated.lines, calculated.line_totals):
        detail = DetallePedido(
            ridpedido=order.ridpedido,
            ridproducto=spec.product.ridproducto if spec.product else None,
            nombreproducto=spec.name[:150],
            descripcion=spec.description,
            cantidad=spec.line.qty,
            preciounitario=totals.unit_net,
            tasaiva=spec.line.tax_rate,
            iva=totals.line_tax,
            subtotal=totals.line_subtotal,
            total=totals.line_total,
            desdeinventario=spec.from_stock,
            cantidadapartada=0,
            imagenurl=spec.image_url,
        )
        db.session.add(detail)
        db.session.flush()
        if spec.personalization:
            db.session.add(DetallePersonalizacion(riddetallepedido=detail.riddetalle, **spec.personalization))
        for extra in spec.extras:
            db.session.add(
                DetalleExtra(
                    riddetallepedido=detail.riddetalle,
                    riddescriptivoextra=extra.item_id,
                    cantidad=extra.qty,
                    preciounitario=extra.line.unit_net,
                )
            )
        dedication = spec.dedication
        if dedication and (dedication.to or dedication.from_name or dedication.message):
            db.session.add(
                Dedicatoria(
                    riddetallepedido=detail.riddetalle,
                    para=dedication.to,
                    departede=dedication.from_name,
                    mensaje=dedication.message,
                )
            )

    if ship:
        address = delivery.address
        db.session.add(
            Envio(
                ridpedido=order.ridpedido,
                nombrereceptor=address.receiver_name,
                telefonoreceptor=address.receiver_phone,
                callenumero=address.street,
                interior=address.interior,
                colonia=address.neighborhood,
                alcaldia=address.borough,
                codigopostal=address.postal_code,
                ciudad=address.city or "CDMX",
                referencias=address.references,
            )
        )
    db.session.flush()

    payment = None
    shortages: list[str] = []
    method = data.charge.method
    if method != "none":
        payment = create_charge(
            order,
            method=method,
            amount=deposit_amount if data.payment_plan == "deposit" else None,
            phone=data.charge.phone,
            expiration_minutes=data.charge.expiration_minutes,
            manual_method=data.charge.manual_method,
            note=data.charge.note,
            fingerprint=fingerprint,
        )
        shortages = recompute_order(order)
    if shortages:
        create_alert(
            PAYMENT_REVIEW,
            title="Falta stock",
            message=f"Venta {order.folio}: sin stock suficiente: " + ", ".join(shortages),
            order=order,
            payment=payment,
        )
    db.session.flush()
    return CreateSaleResult(order=order, payment=payment, token=token)


# --- Consultas -----------------------------------------------------------------
def derived_status(order: Pedido, payments: list[Pago]) -> str:
    """pending | paid | expired | cancelled (la base no guarda "expired")."""
    if order.estadopedido == "Cancelado":
        return "cancelled"
    if order.saldo <= 0:
        return "paid"
    if order.montopagado <= 0:
        pending = any(p.estado == "Pendiente" for p in payments)
        expired = any(p.estado == "Vencido" and p.es_codi for p in payments)
        if expired and not pending:
            return "expired"
    return "pending"


def unpaid_order():
    """Pedido de cualquier canal sin ningún pago (ni uno por revisar).

    No existe para el taller hasta que la persona paga: no se muestra en el libro de
    pedidos, el historial ni la ficha del cliente, ni cuenta como saldo por cobrar.
    """
    return and_(Pedido.estadopago == "pending", Pedido.montopagado <= 0)


unpaid_shop_order = unpaid_order  # nombre anterior


def _status_condition(status: str):
    cancelled = Pedido.estadopedido == "Cancelado"
    has_pending = exists().where(Pago.ridpedido == Pedido.ridpedido, Pago.estado == "Pendiente")
    has_expired = exists().where(
        Pago.ridpedido == Pedido.ridpedido, Pago.estado == "Vencido", Pago.metodopago == "CoDi"
    )
    expired = and_(not_(cancelled), Pedido.montopagado <= 0, Pedido.saldo > 0, not_(has_pending), has_expired)
    return {
        "cancelled": cancelled,
        "paid": and_(not_(cancelled), Pedido.saldo <= 0),
        "expired": expired,
        "pending": and_(not_(cancelled), Pedido.saldo > 0, not_(expired)),
        "revisar": Pedido.estadopago == "revisar",
    }[status]


@dataclass
class SaleFilters:
    date_from: date | None = None
    date_to: date | None = None
    status: str | None = None
    order_status: str | None = None
    payment_status: str | None = None
    channel: str | None = None
    customer_id: int | None = None
    needs_review: bool | None = None
    q: str | None = None

    def conditions(self, *, with_dates: bool = True) -> list:
        conditions = [not_(unpaid_order())]
        if with_dates:
            start, end = local_day_range(self.date_from, self.date_to)
            if start:
                conditions.append(Pedido.fechapedido >= start)
            if end:
                conditions.append(Pedido.fechapedido < end)
        if self.status:
            conditions.append(_status_condition(self.status))
        if self.order_status:
            conditions.append(Pedido.estadopedido == self.order_status)
        if self.payment_status:
            conditions.append(Pedido.estadopago == self.payment_status)
        if self.channel == "printed_qr":
            conditions.append(
                exists().where(Pago.ridpedido == Pedido.ridpedido, Pago.canalcobro == "QRImprimible")
            )
        elif self.channel:
            conditions.append(Pedido.canal == CHANNEL_VALUES[self.channel])
        if self.customer_id is not None:
            conditions.append(Pedido.ridsujeto == self.customer_id)
        if self.needs_review is not None:
            review = Pedido.estadopago == "revisar"
            conditions.append(review if self.needs_review else not_(review))
        if self.q:
            pattern = customers.like_pattern(self.q)
            by_customer = exists().where(
                Sujeto.ridsujeto == Pedido.ridsujeto,
                customers.name_or_phone(self.q, Sujeto.nombrecompleto, Sujeto.telefono),
            )
            conditions.append(or_(Pedido.folio.ilike(pattern, escape="\\"), by_customer))
        return conditions


def full_load():
    return (
        selectinload(Pedido.cliente),
        selectinload(Pedido.sucursal_recoger),
        selectinload(Pedido.envio),
        selectinload(Pedido.pagos),
        selectinload(Pedido.detalles).selectinload(DetallePedido.personalizacion),
        selectinload(Pedido.detalles).selectinload(DetallePedido.extras).selectinload(DetalleExtra.item),
        selectinload(Pedido.detalles).selectinload(DetallePedido.dedicatoria),
    )


def list_sales(filters: SaleFilters, *, limit: int | None = 50, offset: int = 0):
    conditions = filters.conditions()
    total = db.session.scalar(select(func.count()).select_from(Pedido).where(*conditions))
    query = (
        select(Pedido)
        .where(*conditions)
        .options(*full_load())
        .order_by(Pedido.fechapedido.desc(), Pedido.ridpedido.desc())
        .offset(offset)
    )
    if limit is not None:
        query = query.limit(limit)
    orders = list(db.session.scalars(query).all())

    sums = db.session.execute(
        select(
            func.count(),
            func.coalesce(func.sum(Pedido.total), 0),
            func.coalesce(func.sum(Pedido.iva), 0),
            func.coalesce(func.sum(Pedido.montopagado), 0),
            func.coalesce(func.sum(Pedido.saldo), 0),
        ).where(*conditions, Pedido.estadopedido != "Cancelado")
    ).one()
    summary = {
        "count": sums[0],
        "total": to_str(Decimal(sums[1])),
        "tax_total": to_str(Decimal(sums[2])),
        "amount_paid": to_str(Decimal(sums[3])),
        "balance": to_str(Decimal(sums[4])),
    }
    return orders, total, summary


def get_order(order_id: int) -> Pedido:
    order = db.session.scalar(
        select(Pedido).where(Pedido.ridpedido == order_id).options(*full_load())
        .execution_options(populate_existing=True)
    )
    if order is None:
        raise AppError("Venta no encontrada.", code="NOT_FOUND")
    return order


# --- Cambios --------------------------------------------------------------------
def cancel_sale(order_id: int, *, reason: str, restock: bool | None = None) -> Pedido:
    """Cancelar con anticipo: los pagos recibidos se conservan como registro y la
    devolución del dinero se hace fuera del sistema."""
    try:
        order = lock_order(order_id)
        if order is None:
            raise AppError("Venta no encontrada.", code="NOT_FOUND")
        if order.estadopedido == "Cancelado":
            raise AppError("La venta ya está cancelada.", code="INVALID_TRANSITION")
        if order.estadopedido == "Entregado":
            raise AppError(DELIVERED_MESSAGE, code="INVALID_TRANSITION")
        if restock is None:
            restock = current_app.config["RESTOCK_ON_CANCEL"] and order.estadopedido != "Entregado"

        for payment in order_payments(order):
            if payment.estado == "Pendiente":
                payment.estado = "Cancelado"
                payment.nota = append_note(payment.nota, "Venta cancelada.")
        if restock:
            release_stock(order)
        order.estadopedido = "Cancelado"
        order.motivocancelacion = reason
        order.canceladoen = utcnow()
        recompute_order(order)
        db.session.commit()
    except Exception:
        db.session.rollback()
        raise
    return order


DELIVERED_MESSAGE = "El pedido ya se entregó; ya no cambia de estado."


def _check_delivery_proof(order: Pedido, *, code: str | None, skip_reason: str | None) -> None:
    """Un pedido de la tienda solo se entrega con el código del cliente o con un motivo."""
    if order.canal != "TiendaWeb":
        return
    reason = (skip_reason or "").strip()
    if code and delivery_slots.code_matches(order.ridpedido, code):
        return
    if reason:
        order.notainterna = append_note(order.notainterna, f"Entregado sin código: {reason}")
        return
    if code:
        raise AppError("El código de entrega no coincide.", code="DELIVERY_CODE_INVALID")
    raise AppError("Pide al cliente su código de entrega.", code="DELIVERY_CODE_REQUIRED")


def set_order_status(
    order_id: int, status: str, *, delivery_code: str | None = None, skip_code_reason: str | None = None
) -> Pedido:
    """Estado operativo del taller (no cambia nada de dinero).

    "Entregado" es final; un pedido que se recoge no va en ruta; entregar un pedido de
    la tienda pide el código de entrega (o un motivo para omitirlo)."""
    order = lock_order(order_id)
    if order is None:
        raise AppError("Venta no encontrada.", code="NOT_FOUND")
    if order.estadopedido == "Cancelado":
        raise AppError("La venta está cancelada.", code="INVALID_TRANSITION")
    if order.estadopedido == "Entregado":
        raise AppError(DELIVERED_MESSAGE, code="INVALID_TRANSITION")
    if status == "EnRuta" and order.envio is None:
        raise AppError(
            "Un pedido que se recoge en el local no va en ruta.", code="INVALID_TRANSITION", status=400
        )
    if status == "Entregado":
        _check_delivery_proof(order, code=delivery_code, skip_reason=skip_code_reason)
    order.estadopedido = status
    if order.envio is not None:
        order.envio.estadoenvio = {"EnRuta": "EnRuta", "Entregado": "Entregado"}.get(status, "Pendiente")
    db.session.commit()
    return order


@dataclass
class BalanceCharge:
    """Resultado del cobro automático del saldo al entregar un pedido (de cualquier canal)."""

    sent: bool
    amount: Decimal
    message: str


def _balance_charge_phone(order: Pedido) -> str | None:
    if order.estadopedido == "Cancelado":
        return None
    if order.montopagado <= ZERO or order.saldo <= ZERO or order.estadopago == "revisar":
        return None
    customer = order.cliente
    if customer is None or customers.is_walk_in(customer):
        return None
    return customers.normalize_phone(customer.telefono)


def set_order_status_and_charge_balance(
    order_id: int,
    status: str,
    *,
    delivery_code: str | None = None,
    skip_code_reason: str | None = None,
) -> tuple[Pedido, BalanceCharge | None]:
    """Cambia el estado y, si un pedido pasa a Entregado con saldo, le
    manda al cliente una notificación push de CoDi por el saldo (el cliente tiene que
    aceptarla en su banco). El cambio de estado ya está confirmado: si el cobro falla
    se informa, pero no se deshace nada."""
    previous = db.session.scalar(select(Pedido.estadopedido).where(Pedido.ridpedido == order_id))
    try:
        order = set_order_status(
            order_id, status, delivery_code=delivery_code, skip_code_reason=skip_code_reason
        )
    except Exception:
        db.session.rollback()  # suelta el candado del pedido
        raise
    if status != "Entregado" or previous == "Entregado":
        return order, None
    phone = _balance_charge_phone(order)
    if phone is None:
        return order, None
    balance = quantize2(order.saldo)
    suffix = phone[-4:]
    try:
        _, _, reused = charge_and_commit(
            order_id,
            method="push",
            amount=balance,
            phone=phone,
            reuse_if=lambda payment, now: True,
            note="Cobro automático del saldo al entregar el pedido.",
        )
    except AppError as exc:
        reason = str(exc.message if hasattr(exc, "message") else exc).rstrip(".")
    except Exception as exc:  # pey caído, error inesperado: la entrega ya quedó
        current_app.logger.exception("Cobro automático del saldo falló (pedido %s)", order_id)
        reason = str(exc).rstrip(".") if isinstance(exc, pey_client.PeyError) else "error inesperado"
    else:
        verb = "Ya había una notificación de cobro CoDi vigente" if reused else "Se envió la notificación de cobro CoDi"
        return db.session.get(Pedido, order_id), BalanceCharge(
            True, balance, f"{verb} por ${to_str(balance)} al celular terminación {suffix}."
        )
    return db.session.get(Pedido, order_id), BalanceCharge(
        False,
        balance,
        f"No se pudo enviar el cobro del saldo: {reason}. Cóbralo desde Cobrar saldos.",
    )
