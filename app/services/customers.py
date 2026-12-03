"""Clientes (sujetos): reutilización por teléfono, cliente de mostrador y saldos."""

from __future__ import annotations

import re

from sqlalchemy import exists, func, or_, select

from ..extensions import db
from ..models import DetallePedido, Pedido, Sujeto, Usuario
from ..models.views import vw_saldos_clientes
from ..money import ZERO, quantize2, to_str
from ..timeutil import iso_z
from . import settings

WALK_IN_NAME = "Cliente de mostrador"
PHONE_RE = re.compile(r"^[0-9]{10}$")


def normalize_phone(raw: str | None) -> str | None:
    """Acepta "55 1234 5678", "+52 5512345678" o "525512345678"; devuelve 10 dígitos."""
    digits = re.sub(r"\D", "", raw or "")
    if len(digits) == 12 and digits.startswith("52"):
        digits = digits[2:]
    elif len(digits) == 13 and digits.startswith("521"):
        digits = digits[3:]
    return digits if PHONE_RE.match(digits) else None


def walk_in_id() -> int | None:
    raw = settings.get_value(settings.WALK_IN_KEY)
    return int(raw) if raw and raw.isdigit() else None


def walk_in_customer() -> Sujeto:
    """Cliente genérico para ventas sin datos (pedidos.ridsujeto es obligatorio)."""
    rid = walk_in_id()
    if rid is not None:
        customer = db.session.get(Sujeto, rid)
        if customer is not None:
            return customer
    customer = Sujeto(
        nombrecompleto=WALK_IN_NAME,
        notas="Cliente genérico para ventas sin nombre ni teléfono. No usar en anticipos.",
    )
    db.session.add(customer)
    db.session.flush()
    settings.set_value(settings.WALK_IN_KEY, str(customer.ridsujeto))
    db.session.flush()
    return customer


def is_walk_in(customer: Sujeto | None) -> bool:
    return customer is not None and customer.ridsujeto == walk_in_id()


def get_or_create_by_phone(
    *,
    name: str,
    phone: str,
    email: str | None = None,
    accepts_whatsapp: bool = False,
    overwrite: bool = True,
) -> Sujeto:
    """Reutiliza el cliente por teléfono. En el POS (overwrite) se actualiza el
    nombre si viene distinto; la tienda nunca modifica un cliente existente."""
    from ..timeutil import utcnow

    customer = db.session.scalar(select(Sujeto).where(Sujeto.telefono == phone))
    if customer is not None:
        if overwrite:
            if name and customer.nombrecompleto != name:
                customer.nombrecompleto = name
            if email and customer.email != email:
                customer.email = email
            if accepts_whatsapp and not customer.aceptawhatsapp:
                customer.aceptawhatsapp = True
                customer.fechaconsentimientowa = utcnow()
        return customer

    customer = Sujeto(
        nombrecompleto=name,
        telefono=phone,
        email=email,
        aceptawhatsapp=accepts_whatsapp,
        fechaconsentimientowa=utcnow() if accepts_whatsapp else None,
    )
    db.session.add(customer)
    db.session.flush()
    return customer


def like_pattern(text: str) -> str:
    escaped = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def phone_digits(q: str | None) -> str | None:
    """Dígitos si lo escrito parece un teléfono ("55 1234", "+52 55-1234"); si no, None."""
    if not q or not re.fullmatch(r"[0-9\s()+\-]+", q):
        return None
    digits = re.sub(r"\D", "", q)
    if len(digits) >= 12 and digits.startswith("52"):
        digits = digits[2:]
    return digits if len(digits) >= 3 else None


def name_or_phone(q: str, name_column, phone_column):
    """Búsqueda por nombre o por teléfono (aunque se escriba con espacios o guiones)."""
    pattern = like_pattern(q)
    conditions = [name_column.ilike(pattern, escape="\\"), phone_column.like(pattern, escape="\\")]
    digits = phone_digits(q)
    if digits:
        conditions.append(phone_column.like(like_pattern(digits), escape="\\"))
    return or_(*conditions)


def customers_query(*, q: str | None = None, phone: str | None = None):
    """Personas que son clientes: no el genérico ni usuarios sin compras."""
    has_orders = exists().where(Pedido.ridsujeto == Sujeto.ridsujeto)
    is_user = exists().where(Usuario.ridsujeto == Sujeto.ridsujeto)
    query = select(Sujeto).where(or_(~is_user, has_orders))
    rid = walk_in_id()
    if rid is not None:
        query = query.where(Sujeto.ridsujeto != rid)
    if q:
        query = query.where(name_or_phone(q, Sujeto.nombrecompleto, Sujeto.telefono))
    if phone:
        # Autocompletar: con 10 dígitos es exacto; con menos, empieza con lo escrito.
        digits = phone_digits(phone) or re.sub(r"\D", "", phone)
        if len(digits) == 12 and digits.startswith("52"):
            digits = digits[2:]
        if digits:
            query = query.where(
                Sujeto.telefono == digits if len(digits) >= 10 else Sujeto.telefono.like(digits + "%")
            )
    return query


def balances(status: str, q: str | None = None) -> dict:
    """Lista "Con saldo pendiente" o "Liquidados" a partir de vw_saldos_clientes."""
    view = vw_saldos_clientes
    query = select(view)
    query = query.where(view.c.estado == ("Con saldo" if status == "pending" else "Liquidado"))
    if q:
        query = query.where(name_or_phone(q, view.c.nombrecompleto, view.c.telefono))
    order = view.c.saldo.desc() if status == "pending" else view.c.fechaliquidacion.desc().nulls_last()
    rows = db.session.execute(query.order_by(order, view.c.ridsujeto)).mappings().all()

    ids = [row["ridsujeto"] for row in rows]
    products: dict[int, list[str]] = {}
    open_sales: dict[int, int] = {}
    if ids:
        counted = (
            Pedido.ridsujeto.in_(ids),
            Pedido.estadopedido != "Cancelado",
            Pedido.estadopago.in_(("partial", "paid", "revisar")),
        )
        name_rows = db.session.execute(
            select(Pedido.ridsujeto, DetallePedido.nombreproducto)
            .join(DetallePedido, DetallePedido.ridpedido == Pedido.ridpedido)
            .where(*counted)
            .order_by(Pedido.ridpedido.desc(), DetallePedido.riddetalle)
        ).all()
        for rid, name in name_rows:
            names = products.setdefault(rid, [])
            if name not in names:
                names.append(name)
        open_sales = dict(
            db.session.execute(
                select(Pedido.ridsujeto, func.count())
                .where(*counted, Pedido.saldo > 0)
                .group_by(Pedido.ridsujeto)
            ).all()
        )

    items = [
        {
            "customer": {"id": r["ridsujeto"], "name": r["nombrecompleto"], "phone": r["telefono"]},
            "status": "pending" if r["estado"] == "Con saldo" else "settled",
            "status_label": "Anticipo pagado" if r["estado"] == "Con saldo" else "Liquidado",
            "sales": r["pedidos"],
            "open_sales": open_sales.get(r["ridsujeto"], 0),
            "products": products.get(r["ridsujeto"], []),
            "total": to_str(r["totalvendido"]),
            "amount_paid": to_str(r["totalabonado"]),
            "balance": to_str(r["saldo"]),
            "last_payment_at": iso_z(r["fechaultimopago"]),
            "settled_at": iso_z(r["fechaliquidacion"]),
        }
        for r in rows
    ]
    total_balance = quantize2(sum((r["saldo"] for r in rows), ZERO))
    return {"items": items, "summary": {"customers": len(items), "balance": to_str(total_balance)}}
