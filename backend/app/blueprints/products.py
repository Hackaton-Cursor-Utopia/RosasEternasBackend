"""CRUD de productos + POST /api/uploads/image (paso 2.3, 4.1 #5-9, 5.2-6)."""

from __future__ import annotations

from flask import Blueprint, jsonify, request

from ..errors import AppError
from ..extensions import db
from ..integrations import storage
from ..models.product import Product
from ..schemas.products import ProductCreateIn, ProductUpdateIn, serialize_product
from ..security import login_required
from ..services.products import create_product, update_product

bp = Blueprint("products", __name__)

_MAX_LIMIT = 100
_DEFAULT_LIMIT = 50


def _get_or_404(product_id: int) -> Product:
    product = db.session.get(Product, product_id)
    if product is None:
        raise AppError("Producto no encontrado.", status=404, code="NOT_FOUND")
    return product


@bp.route("/api/products", methods=["GET"])
@login_required
def list_products():
    query = Product.query

    q = request.args.get("q")
    if q:
        query = query.filter(Product.name.ilike(f"%{q}%"))

    active = request.args.get("active")
    if active is not None:
        query = query.filter(Product.is_active == (active.lower() in ("1", "true")))

    season = request.args.get("season")
    if season:
        query = query.filter(Product.season == season)

    limit = min(request.args.get("limit", _DEFAULT_LIMIT, type=int), _MAX_LIMIT)
    offset = request.args.get("offset", 0, type=int)

    total = query.count()
    items = query.order_by(Product.name).limit(limit).offset(offset).all()
    return jsonify({"items": [serialize_product(product) for product in items], "total": total})


@bp.route("/api/products/<int:product_id>", methods=["GET"])
@login_required
def get_product(product_id: int):
    return jsonify(serialize_product(_get_or_404(product_id)))


@bp.route("/api/products", methods=["POST"])
@login_required
def post_product():
    payload = ProductCreateIn.model_validate(request.get_json(force=True, silent=False) or {})
    product = create_product(payload)
    return jsonify(serialize_product(product)), 201


@bp.route("/api/products/<int:product_id>", methods=["PUT"])
@login_required
def put_product(product_id: int):
    product = _get_or_404(product_id)
    payload = ProductUpdateIn.model_validate(request.get_json(force=True, silent=False) or {})
    product = update_product(product, payload)
    return jsonify(serialize_product(product))


@bp.route("/api/uploads/image", methods=["POST"])
@login_required
def upload_image():
    file = request.files.get("imagen")
    if not file:
        raise AppError("Selecciona una imagen.", status=400, code="VALIDATION_ERROR")
    try:
        url = storage.upload_image(file)
    except storage.ImageValidationError as exc:
        raise AppError(str(exc), status=400, code="INVALID_IMAGE") from exc
    return jsonify(url=url), 201
