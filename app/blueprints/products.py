"""Productos y POST /api/uploads/image. El catálogo (GET) es público; crear,
editar y subir fotos requiere sesión. No hay DELETE (D13)."""

from __future__ import annotations

from botocore.exceptions import BotoCoreError, ClientError
from flask import Blueprint, current_app, jsonify, request
from sqlalchemy import or_, select
from sqlalchemy.orm import selectinload

from ..errors import AppError
from ..extensions import db
from ..http import bool_arg, int_arg, parse_body, text_arg
from ..integrations import storage
from ..models import Producto
from ..schemas.products import ProductCreateIn, ProductUpdateIn, serialize_product
from ..security import is_authenticated, login_required
from ..services import settings
from ..services.customers import like_pattern
from ..services.products import create_product, update_product

bp = Blueprint("products", __name__)

_R2_SETTINGS = ("R2_ACCOUNT_ID", "R2_ACCESS_KEY_ID", "R2_SECRET_ACCESS_KEY", "R2_BUCKET", "R2_PUBLIC_URL")


def _serialize(product: Producto) -> dict:
    return serialize_product(product, deposit_percent=settings.deposit_percent())


def _get_or_404(product_id: int) -> Producto:
    product = db.session.get(Producto, product_id) if product_id <= 2_147_483_647 else None
    if product is None:
        raise AppError("Producto no encontrado.", code="NOT_FOUND")
    return product


@bp.route("/api/products", methods=["GET"])
def list_products():
    """Devuelve un arreglo. Sin sesión solo salen los productos activos."""
    query = select(Producto).options(selectinload(Producto.ocasion), selectinload(Producto.coleccion))
    if is_authenticated():
        active = bool_arg("active")
        if active is not None:
            query = query.where(Producto.activo.is_(active))
    else:
        query = query.where(Producto.activo.is_(True))

    q = text_arg("q")
    if q:
        pattern = like_pattern(q)
        query = query.where(
            or_(
                Producto.nombreramo.ilike(pattern, escape="\\"),
                Producto.sku.ilike(pattern, escape="\\"),
            )
        )
    category = text_arg("category", 60)
    if category:
        query = query.where(Producto.categoria == category)
    seasonal = bool_arg("seasonal")
    if seasonal is not None:
        query = query.where(Producto.estemporada.is_(seasonal))
    if bool_arg("out_of_stock"):
        query = query.where(Producto.stock == 0)

    limit = int_arg("limit", None, minimum=1, maximum=1000)
    query = query.order_by(Producto.ridproducto.desc()).offset(int_arg("offset", 0))
    if limit:
        query = query.limit(limit)
    percent = settings.deposit_percent()
    return jsonify(
        [serialize_product(p, deposit_percent=percent) for p in db.session.scalars(query).all()]
    )


@bp.route("/api/products/<int:product_id>", methods=["GET"])
def get_product(product_id: int):
    product = _get_or_404(product_id)
    if not product.activo and not is_authenticated():
        raise AppError("Producto no encontrado.", code="NOT_FOUND")
    return jsonify(_serialize(product))


@bp.route("/api/products", methods=["POST"])
@login_required
def post_product():
    payload = parse_body(ProductCreateIn)
    return jsonify(_serialize(create_product(payload.changes()))), 201


@bp.route("/api/products/<int:product_id>", methods=["PUT"])
@login_required
def put_product(product_id: int):
    product = _get_or_404(product_id)
    payload = parse_body(ProductUpdateIn)
    return jsonify(_serialize(update_product(product, payload.changes())))


@bp.route("/api/uploads/image", methods=["POST"])
@login_required
def upload_image():
    """Usa storage.py de José (valida, reduce a 1200 px, convierte a WebP y sube a R2)."""
    file = request.files.get("imagen")
    if not file:
        raise AppError("Selecciona una imagen.", details={"fields": {"imagen": "Requerida"}})
    unavailable = AppError(
        "El almacenamiento de imágenes no está disponible. Revisa las variables R2_*.",
        code="STORAGE_UNAVAILABLE",
    )
    if not all(current_app.config.get(name) for name in _R2_SETTINGS):
        raise unavailable
    try:
        url = storage.upload_image(file)
    except (BotoCoreError, ClientError, RuntimeError) as exc:
        current_app.logger.warning("Fallo al subir a R2: %s", type(exc).__name__)
        raise unavailable from exc
    return jsonify(url=url), 201
