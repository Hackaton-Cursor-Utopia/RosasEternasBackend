"""Ventas, cobros, cancelación, revisión de pagos, CSV y QR imprimibles.

Todo requiere la sesión de Miguel.
"""

from __future__ import annotations

from flask import Blueprint, Response, jsonify, request
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from ..extensions import db
from ..http import bool_arg, choice_arg, date_arg, int_arg, pagination, parse_body, text_arg
from ..models import QRImprimible
from ..models.sale import ESTADOS_PAGO_PEDIDO, ESTADOS_PEDIDO
from ..schemas.sales import (
    CancelIn,
    PaymentCreateIn,
    PrintableQrIn,
    ReviewIn,
    SaleCreateIn,
    SaleStatusIn,
    serialize_payment,
    serialize_printable_qr,
    serialize_sale,
    serialize_sale_summary,
)
from ..security import login_required
from ..services import csv_export, printable_qrs
from ..services.charges import charge_and_commit
from ..services.payments import resolve_review
from ..services.sales import (
    SaleFilters,
    cancel_sale,
    create_sale,
    get_order,
    list_sales,
    set_order_status,
)
from ..timeutil import to_local, utcnow

bp = Blueprint("sales", __name__)

_STATUS_FILTERS = ("pending", "paid", "cancelled", "expired", "revisar")
_CHANNEL_FILTERS = ("pos", "express", "shop", "printed_qr")
_ORDER_STATUS = {
    "pendiente": "Pendiente",
    "taller": "Taller",
    "listo": "Listo",
    "envio": "EnRuta",
    "entregado": "Entregado",
}


def _filters() -> SaleFilters:
    return SaleFilters(
        date_from=date_arg("from"),
        date_to=date_arg("to"),
        status=choice_arg("status", _STATUS_FILTERS),
        order_status=choice_arg("order_status", ESTADOS_PEDIDO),
        payment_status=choice_arg("payment_status", ESTADOS_PAGO_PEDIDO),
        channel=choice_arg("channel", _CHANNEL_FILTERS),
        customer_id=int_arg("customer_id"),
        needs_review=bool_arg("needs_review"),
        q=text_arg("q"),
    )


@bp.route("/api/sales", methods=["GET"])
@login_required
def list_():
    limit, offset = pagination()
    orders, total, summary = list_sales(_filters(), limit=limit, offset=offset)
    return jsonify(
        {
            "items": [serialize_sale_summary(o) for o in orders],
            "total": total,
            "limit": limit,
            "offset": offset,
            "summary": summary,
        }
    )


@bp.route("/api/sales", methods=["POST"])
@login_required
def create():
    payload = parse_body(SaleCreateIn)
    result = create_sale(payload)
    payment_id = result.payment.ridpago if result.payment is not None else None
    order = get_order(result.order.ridpedido)
    payment = next((p for p in order.pagos if p.ridpago == payment_id), None)
    return (
        jsonify(
            {
                "sale": serialize_sale(order),
                "payment": serialize_payment(payment),
                # Para compartir la página de estado; solo se conoce al crear.
                "order_token": result.token,
            }
        ),
        # 200: era un doble envío y se devuelve la venta que ya existía.
        200 if result.duplicate else 201,
    )


@bp.route("/api/sales/export.csv", methods=["GET"])
@login_required
def export_csv():
    by = choice_arg("by", ("payment", "sale")) or "payment"
    filters = _filters()
    content = csv_export.by_payment(filters) if by == "payment" else csv_export.by_sale(filters)
    stamp = to_local(utcnow()).strftime("%Y%m%d")
    return Response(
        content,
        content_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="rosas-{by}-{stamp}.csv"'},
    )


@bp.route("/api/sales/<int:order_id>", methods=["GET"])
@login_required
def detail(order_id: int):
    return jsonify(serialize_sale(get_order(order_id)))


@bp.route("/api/sales/<int:order_id>/payments", methods=["POST"])
@login_required
def create_payment(order_id: int):
    payload = parse_body(PaymentCreateIn)
    _, payment, reused = charge_and_commit(
        order_id,
        method=payload.method,
        amount=payload.amount,
        phone=payload.phone,
        expiration_minutes=payload.expiration_minutes,
        manual_method=payload.manual_method,
        note=payload.note,
        # Un cobro pendiente igual y vigente se devuelve en vez de crear otro.
        reuse_if=None if payload.force_new else (lambda p, now: True),
    )
    payment_id = payment.ridpago
    order = get_order(order_id)
    payment = next(p for p in order.pagos if p.ridpago == payment_id)
    body = {"sale": serialize_sale(order), "payment": serialize_payment(payment)}
    return jsonify(body), 200 if reused else 201


@bp.route("/api/sales/<int:order_id>/cancel", methods=["POST"])
@login_required
def cancel(order_id: int):
    payload = parse_body(CancelIn)
    cancel_sale(order_id, reason=payload.reason, restock=payload.restock)
    return jsonify(serialize_sale(get_order(order_id)))


@bp.route("/api/sales/<int:order_id>/status", methods=["PATCH"])
@login_required
def change_status(order_id: int):
    payload = parse_body(SaleStatusIn)
    set_order_status(order_id, _ORDER_STATUS[payload.status])
    return jsonify(serialize_sale(get_order(order_id)))


@bp.route("/api/payments/<int:payment_id>/review", methods=["POST"])
@login_required
def review(payment_id: int):
    payload = parse_body(ReviewIn)
    order, _ = resolve_review(payment_id, decision=payload.decision, note=payload.note)
    order = get_order(order.ridpedido)
    payment = next(p for p in order.pagos if p.ridpago == payment_id)
    return jsonify({"sale": serialize_sale(order), "payment": serialize_payment(payment)})


@bp.route("/api/printable-qrs", methods=["GET"])
@login_required
def list_printable():
    query = select(QRImprimible).options(selectinload(QRImprimible.producto))
    active = bool_arg("active")
    if active is not None:
        query = query.where(QRImprimible.activo.is_(active))
    if request.args.get("product_id"):
        query = query.where(QRImprimible.ridproducto == int_arg("product_id"))
    items = db.session.scalars(query.order_by(QRImprimible.ridqrimprimible.desc())).all()
    return jsonify({"items": [serialize_printable_qr(qr) for qr in items]})


@bp.route("/api/printable-qrs", methods=["POST"])
@login_required
def create_printable():
    payload = parse_body(PrintableQrIn)
    qr, created = printable_qrs.create_printable_qr(payload.product_id, force_new=payload.force_new)
    return jsonify(serialize_printable_qr(qr)), 201 if created else 200


@bp.route("/api/printable-qrs/<int:qr_id>/deactivate", methods=["POST"])
@login_required
def deactivate_printable(qr_id: int):
    return jsonify(serialize_printable_qr(printable_qrs.deactivate(qr_id)))
