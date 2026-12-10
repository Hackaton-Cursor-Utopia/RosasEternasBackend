"""GET /api/customers, PUT /api/customers/:id (paso 2.4, 4.1 #10 y #13).

Saldos (`GET /customers/balances`) y detalle con ventas/pagos
(`GET /customers/:id`) son el paso 3.4, todavía no construido.
"""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from ..errors import AppError
from ..extensions import db
from ..models.customer import Customer
from ..schemas.customers import CustomerUpdateIn, serialize_customer
from ..security import login_required

bp = Blueprint("customers", __name__)

_MAX_LIMIT = 100
_DEFAULT_LIMIT = 50


@bp.route("/api/customers", methods=["GET"])
@login_required
def list_customers():
    query = Customer.query

    q = request.args.get("q")
    if q:
        query = query.filter(Customer.name.ilike(f"%{q}%"))

    phone = request.args.get("phone")
    if phone:
        query = query.filter(Customer.phone == phone)

    limit = min(request.args.get("limit", _DEFAULT_LIMIT, type=int), _MAX_LIMIT)
    offset = request.args.get("offset", 0, type=int)

    total = query.count()
    items = query.order_by(Customer.name).limit(limit).offset(offset).all()
    return jsonify({"items": [serialize_customer(customer) for customer in items], "total": total})


@bp.route("/api/customers/<int:customer_id>", methods=["PUT"])
@login_required
def put_customer(customer_id: int):
    customer = db.session.get(Customer, customer_id)
    if customer is None:
        raise AppError("Cliente no encontrado.", status=404, code="NOT_FOUND")

    payload = CustomerUpdateIn.model_validate(request.get_json(force=True, silent=False) or {})
    for field, value in payload.model_dump(exclude_unset=True).items():
        setattr(customer, field, value)

    db.session.commit()
    return jsonify(serialize_customer(customer))
