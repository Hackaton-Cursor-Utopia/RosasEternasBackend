"""Clientes: lista, edición, saldos y detalle con ventas y pagos."""

from __future__ import annotations

from flask import Blueprint, jsonify
from sqlalchemy import and_, func, not_, select

from ..errors import AppError
from ..extensions import db
from ..http import choice_arg, pagination, parse_body, text_arg
from ..models import Pedido, Sujeto
from ..money import ZERO, to_str
from ..schemas.customers import CustomerUpdateIn, serialize_customer
from ..schemas.sales import serialize_payment, serialize_sale_summary
from ..security import login_required
from ..services import customers as service
from ..services.sales import full_load

bp = Blueprint("customers", __name__)


def _get_or_404(customer_id: int) -> Sujeto:
    customer = db.session.get(Sujeto, customer_id) if customer_id <= 2_147_483_647 else None
    if customer is None:
        raise AppError("Cliente no encontrado.", code="NOT_FOUND")
    return customer


@bp.route("/api/customers", methods=["GET"])
@login_required
def list_customers():
    query = service.customers_query(q=text_arg("q"), phone=text_arg("phone", 20))
    limit, offset = pagination()
    total = db.session.scalar(select(func.count()).select_from(query.subquery()))
    items = db.session.scalars(
        query.order_by(Sujeto.nombrecompleto, Sujeto.ridsujeto).limit(limit).offset(offset)
    ).all()
    return jsonify({"items": [serialize_customer(c) for c in items], "total": total})


@bp.route("/api/customers/balances", methods=["GET"])
@login_required
def customer_balances():
    status = choice_arg("status", ("pending", "settled")) or "pending"
    return jsonify(service.balances(status, text_arg("q")))


@bp.route("/api/customers/<int:customer_id>", methods=["GET"])
@login_required
def customer_detail(customer_id: int):
    customer = _get_or_404(customer_id)
    # Un pedido web sin ningún pago lo pudo crear cualquiera con ese teléfono:
    # no entra en la ficha del cliente (sigue en el historial de ventas).
    unpaid_web = and_(
        Pedido.canal == "TiendaWeb", Pedido.estadopago == "pending", Pedido.montopagado <= 0
    )
    orders = db.session.scalars(
        select(Pedido)
        .where(Pedido.ridsujeto == customer_id, not_(unpaid_web))
        .options(*full_load())
        .order_by(Pedido.fechapedido.desc(), Pedido.ridpedido.desc())
    ).all()
    # Las canceladas se muestran, pero no cuentan en los totales.
    alive = [o for o in orders if o.estadopedido != "Cancelado"]
    payments = sorted(
        ((o, p) for o in orders for p in o.pagos),
        key=lambda pair: (pair[1].pagadoen or pair[1].fechapago, pair[1].ridpago),
        reverse=True,
    )
    return jsonify(
        {
            "customer": serialize_customer(customer),
            "sales": [serialize_sale_summary(o) for o in orders],
            "payments": [{**serialize_payment(p), "folio": o.folio} for o, p in payments],
            "totals": {
                "total": to_str(sum((o.total for o in alive), ZERO)),
                "amount_paid": to_str(sum((o.montopagado for o in alive), ZERO)),
                "balance": to_str(sum((o.saldo for o in alive), ZERO)),
            },
        }
    )


@bp.route("/api/customers/<int:customer_id>", methods=["PUT"])
@login_required
def put_customer(customer_id: int):
    customer = _get_or_404(customer_id)
    payload = parse_body(CustomerUpdateIn)
    changes = payload.model_dump(exclude_unset=True)
    if changes.get("name"):
        customer.nombrecompleto = changes["name"]
    if "notes" in changes:
        customer.notas = changes["notes"]
    db.session.commit()
    return jsonify(serialize_customer(customer))
