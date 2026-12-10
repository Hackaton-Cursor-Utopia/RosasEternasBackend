"""POST /api/sales, GET /api/sales/:id, GET /api/sales (paso 2.5, 4.1-4.3).

Pendiente: cobros adicionales, cancelación, revisión de pagos, export y QR
imprimibles (pasos 3.1, 3.2, 3.5, 3.6). No implementar todavía.
"""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from ..errors import AppError
from ..extensions import db
from ..models.sale import Sale
from ..schemas.sales import SaleCreateIn, serialize_payment, serialize_sale
from ..security import login_required
from ..services.sales import create_sale

bp = Blueprint("sales", __name__)

_MAX_LIMIT = 100
_DEFAULT_LIMIT = 50


@bp.route("/api/sales", methods=["POST"])
@login_required
def post_sale():
    payload = SaleCreateIn.model_validate(request.get_json(force=True, silent=False) or {})
    result = create_sale(payload)
    body = {
        "sale": serialize_sale(result.sale, include_payments=False),
        "payment": serialize_payment(result.payment),
    }
    return jsonify(body), 201


@bp.route("/api/sales/<int:sale_id>", methods=["GET"])
@login_required
def get_sale(sale_id: int):
    sale = db_get_sale_or_404(sale_id)
    return jsonify(serialize_sale(sale, include_items=True, include_payments=True))


def db_get_sale_or_404(sale_id: int) -> Sale:
    sale = db.session.get(Sale, sale_id)
    if sale is None:
        raise AppError("Venta no encontrada.", status=404, code="NOT_FOUND")
    return sale


@bp.route("/api/sales", methods=["GET"])
@login_required
def list_sales():
    query = Sale.query

    status = request.args.get("status")
    if status:
        query = query.filter(Sale.status == status)

    payment_status = request.args.get("payment_status")
    if payment_status:
        query = query.filter(Sale.payment_status == payment_status)

    channel = request.args.get("channel")
    if channel:
        query = query.filter(Sale.channel == channel)

    customer_id = request.args.get("customer_id", type=int)
    if customer_id:
        query = query.filter(Sale.customer_id == customer_id)

    needs_review = request.args.get("needs_review")
    if needs_review is not None:
        query = query.filter(Sale.needs_review == (needs_review.lower() in ("1", "true")))

    limit = min(request.args.get("limit", _DEFAULT_LIMIT, type=int), _MAX_LIMIT)
    offset = request.args.get("offset", 0, type=int)

    total = query.count()
    items = query.order_by(Sale.created_at.desc()).limit(limit).offset(offset).all()

    return jsonify({"items": [serialize_sale(sale, include_items=False) for sale in items], "total": total})
