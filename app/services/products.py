"""Alta y edición de productos. La imagen vieja se borra de R2 DESPUÉS del
commit, nunca antes (5.2-6). No hay borrado: se desactivan (D13)."""

from __future__ import annotations

import logging
import secrets
from decimal import Decimal

from sqlalchemy import func, select

from ..errors import AppError
from ..extensions import db
from ..integrations import storage
from ..models import Producto
from ..money import positive_money, quantize2
from . import catalog
from .pricing import DEFAULT_TAX_RATE, net_price

logger = logging.getLogger("rosas.products")

SOLD_OUT_BADGE = "Agotado"


def _tax_rate(value) -> Decimal:
    rate = Decimal(str(value))
    if not rate.is_finite() or rate < 0 or rate > 1:
        raise AppError("La tasa de IVA debe estar entre 0 y 1.", details={"fields": {"tax_rate": "0 a 1"}})
    return rate.quantize(Decimal("0.0001"))


def _catalog_id(catalog_name: str, ref) -> int | None:
    if ref in (None, "", "todas"):
        return None
    return catalog.require_item(catalog_name, ref).riddescriptivo


def _new_sku() -> str:
    return f"RE-{secrets.token_hex(4).upper()}"


def _check_sku(sku: str, *, exclude_id: int | None = None) -> None:
    query = select(Producto.ridproducto).where(Producto.sku == sku)
    if exclude_id is not None:
        query = query.where(Producto.ridproducto != exclude_id)
    if db.session.scalar(query) is not None:
        raise AppError(f"Ya existe un producto con el SKU {sku}.", code="CONFLICT")


def apply_changes(product: Producto, data: dict) -> None:
    """Aplica solo los campos presentes (nombres ya normalizados por el esquema)."""
    if "sku" in data and data["sku"]:
        _check_sku(data["sku"], exclude_id=product.ridproducto)
        product.sku = data["sku"]
    simple = {
        "name": "nombreramo",
        "description": "descripcion",
        "category": "categoria",
        "color": "color",
        "pieces": "cantidadrosas",
        "stock": "stock",
        "badge": "badge",
        "is_seasonal": "estemporada",
        "is_active": "activo",
    }
    for field, column in simple.items():
        if field in data:
            value = data[field]
            if value is None and column in ("nombreramo", "categoria", "cantidadrosas", "stock", "estemporada", "activo"):
                continue
            setattr(product, column, value)
    if "kind" in data and data["kind"]:
        product.tipo = "Producto" if data["kind"].lower() == "producto" else "Arreglo"
    if "image_url" in data:
        product.imageurl = data["image_url"] or None
    if "occasion" in data:
        product.ridocasion = _catalog_id(catalog.OCCASIONS, data["occasion"])
    if "collection" in data:
        product.ridcoleccion = _catalog_id(catalog.COLLECTIONS, data["collection"])
    if data.get("tax_rate") is not None:
        product.tasaiva = _tax_rate(data["tax_rate"])
    if data.get("price_net") is not None:
        product.preciosiniva = positive_money(data["price_net"])
    elif data.get("price_final") is not None:
        # El front captura el precio con IVA; se guarda sin IVA (columna preciosiniva).
        rate = Decimal(str(product.tasaiva))
        product.preciosiniva = positive_money(net_price(positive_money(data["price_final"]), rate))
    if "suggested_deposit" in data:
        value = data["suggested_deposit"]
        product.montoanticiposugerido = positive_money(value) if value is not None else None

    status = data.get("status")
    if status == "agotado":
        product.stock = 0
        product.badge = SOLD_OUT_BADGE
        product.activo = True
    elif status == "activo":
        product.activo = True
        if product.badge == SOLD_OUT_BADGE and (product.stock or 0) > 0:
            product.badge = None
    elif status == "inactivo":
        product.activo = False


def create_product(data: dict) -> Producto:
    if data.get("price_net") is None and data.get("price_final") is None:
        raise AppError("Falta el precio.", details={"fields": {"price_net": "Requerido"}})
    product = Producto(
        sku=data.get("sku") or _new_sku(),
        nombreramo=data["name"],
        stock=data.get("stock") or 0,
        tasaiva=DEFAULT_TAX_RATE,
        activo=True,
    )
    _check_sku(product.sku)
    apply_changes(product, {k: v for k, v in data.items() if k != "sku"})
    db.session.add(product)
    db.session.commit()
    return product


def update_product(product: Producto, data: dict) -> Producto:
    old_image_url = product.imageurl
    apply_changes(product, data)
    db.session.commit()
    if old_image_url and old_image_url != product.imageurl:
        _delete_unused_image(old_image_url)
    return product


def _delete_unused_image(url: str) -> None:
    in_use = db.session.scalar(select(func.count()).select_from(Producto).where(Producto.imageurl == url))
    if in_use:
        return
    try:
        storage.delete_image(url)
    except Exception as exc:  # noqa: BLE001 - el cambio ya se guardó; solo queda una foto huérfana
        logger.warning("No se pudo borrar la imagen anterior de R2: %s", type(exc).__name__)


def final_price(product: Producto) -> Decimal:
    return quantize2(product.preciosiniva * (Decimal(1) + Decimal(str(product.tasaiva))))
