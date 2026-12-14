"""Entrada y salida de /api/products.

La respuesta junta dos contratos: los campos en español y numéricos que usa el
front actual (`Frontend/src/types/models.ts`) y los del diseño (dinero como
string). La entrada acepta ambos nombres.
"""

from __future__ import annotations

from decimal import Decimal
from typing import Literal

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, field_validator

from ..money import quantize2, to_number, to_str
from ..services.products import final_price
from ..timeutil import iso_z


def validate_image_url(value: str | None) -> str | None:
    """Misma regla para la imagen de un producto y la foto de una venta express."""
    if value and not value.startswith(("https://", "http://", "/")):
        raise ValueError("La imagen debe ser una URL http(s) o una ruta que empiece con '/'.")
    return value


def _alias(*names: str):
    return AliasChoices(*names)


class _ProductFields(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=150, validation_alias=_alias("name", "nombre"))
    sku: str | None = Field(default=None, max_length=30)
    description: str | None = Field(
        default=None, max_length=2000, validation_alias=_alias("description", "descripcion")
    )
    image_url: str | None = Field(default=None, max_length=2000, validation_alias=_alias("image_url", "imagenUrl"))
    price_net: Decimal | None = None
    price_final: Decimal | None = Field(
        default=None, validation_alias=_alias("price_final", "precioUnitario", "precio_unitario")
    )
    tax_rate: Decimal | None = Field(default=None, validation_alias=_alias("tax_rate", "tasaIva"))
    suggested_deposit: Decimal | None = Field(
        default=None, validation_alias=_alias("suggested_deposit", "montoAnticipo")
    )
    stock: int | None = Field(default=None, ge=0, le=1_000_000)
    pieces: int | None = Field(default=None, ge=0, le=10_000, validation_alias=_alias("pieces", "piezas"))
    category: str | None = Field(default=None, min_length=1, max_length=60, validation_alias=_alias("category", "categoria"))
    color: str | None = Field(default=None, max_length=60)
    badge: str | None = Field(default=None, max_length=40)
    kind: Literal["arreglo", "producto"] | None = Field(default=None, validation_alias=_alias("kind", "tipo"))
    occasion: int | str | None = Field(default=None, validation_alias=_alias("occasion", "ocasion"))
    collection: int | str | None = Field(default=None, validation_alias=_alias("collection", "coleccion"))
    is_seasonal: bool | None = Field(default=None, validation_alias=_alias("is_seasonal", "esTemporada"))
    is_active: bool | None = Field(default=None, validation_alias=_alias("is_active", "activo"))
    status: Literal["activo", "inactivo", "agotado"] | None = Field(
        default=None, validation_alias=_alias("status", "estado")
    )

    @field_validator("image_url")
    @classmethod
    def _url_segura(cls, value: str | None) -> str | None:
        return validate_image_url(value)

    def changes(self) -> dict:
        """Solo los campos que mandó el cliente."""
        return self.model_dump(exclude_unset=True)


class ProductCreateIn(_ProductFields):
    name: str = Field(min_length=1, max_length=150, validation_alias=_alias("name", "nombre"))


class ProductUpdateIn(_ProductFields):
    """Actualización parcial (PUT), igual que el README de José (D13)."""


def serialize_product(product, *, deposit_percent: Decimal) -> dict:
    price = final_price(product)
    tax_amount = quantize2(price - product.preciosiniva)
    deposit = product.montoanticiposugerido
    if deposit is None:
        deposit = quantize2(price * deposit_percent / Decimal(100))
    if not product.activo:
        status = "inactivo"
    elif product.stock == 0:
        status = "agotado"
    else:
        status = "activo"
    badge = "Agotado" if status == "agotado" else product.badge
    rate = Decimal(str(product.tasaiva)).normalize()
    return {
        # Contrato del front (Producto)
        "id": str(product.ridproducto),
        "sku": product.sku,
        "nombre": product.nombreramo,
        "descripcion": product.descripcion or "",
        "tipo": "producto" if product.tipo == "Producto" else "arreglo",
        "categoria": product.categoria,
        "ocasion": product.ocasion.clave if product.ocasion else None,
        "coleccion": product.coleccion.clave if product.coleccion else None,
        "color": product.color,
        "piezas": product.cantidadrosas,
        "stock": product.stock,
        "badge": badge,
        "image_url": product.imageurl,
        "estado": status,
        "precioUnitario": to_number(price),
        "montoAnticipo": to_number(deposit),
        "tasaIva": float(rate),
        "ivaIncluido": True,
        "creadoEn": iso_z(product.creadoen),
        "actualizadoEn": iso_z(product.actualizadoen),
        # Contrato del diseño (dinero como string)
        "name": product.nombreramo,
        "price_net": to_str(product.preciosiniva),
        "tax_rate": format(rate, "f"),
        "tax_amount": to_str(tax_amount),
        "price_final": to_str(price),
        "is_active": product.activo,
        "is_seasonal": product.estemporada,
    }


def serialize_shop_product(product) -> dict:
    """Catálogo de la tienda: sin precio neto ni cantidad en inventario."""
    return {
        "id": product.ridproducto,
        "name": product.nombreramo,
        "description": product.descripcion or "",
        "category": product.categoria,
        "pieces": product.cantidadrosas,
        "color": product.color,
        "badge": product.badge,
        "image_url": product.imageurl,
        "price": to_str(final_price(product)),
        "is_seasonal": product.estemporada,
        "occasion": product.ocasion.clave if product.ocasion else None,
        "available": True,
    }
