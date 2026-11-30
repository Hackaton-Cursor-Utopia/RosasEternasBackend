"""Catálogos dinámicos: ocasiones, colecciones, colores, listones, papeles,
extras, tarifas y capas del ramo. Se cargan con DataBase/seed.sql."""

from __future__ import annotations

import re
import unicodedata
from decimal import Decimal

from flask import Blueprint, jsonify
from pydantic import AliasChoices, BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from ..errors import AppError
from ..extensions import db
from ..http import parse_body
from ..models import CatalogoDescriptivo, CatalogoMaestro
from ..money import D, quantize2, to_number
from ..security import is_authenticated, login_required
from ..services import catalog

bp = Blueprint("catalogos", __name__)


class _ItemFields(BaseModel):
    model_config = ConfigDict(str_strip_whitespace=True)

    valorhex: str | None = Field(
        default=None, pattern=r"^#[0-9A-Fa-f]{6}$", validation_alias=AliasChoices("valorhex", "hex")
    )
    icono: str | None = Field(default=None, max_length=60, validation_alias=AliasChoices("icono", "icon"))
    valornumerico: int | None = Field(default=None, ge=1, le=1_000_000)
    precioextra: Decimal | None = Field(
        default=None, validation_alias=AliasChoices("precioextra", "precioExtra")
    )
    orden: int | None = Field(default=None, ge=0, le=1_000_000)
    activo: bool | None = None
    image_url: str | None = Field(
        default=None,
        max_length=2000,
        pattern=r"^(https?://|/).*",
        validation_alias=AliasChoices("image_url", "imageurl"),
    )


class ItemCreateIn(_ItemFields):
    nombre: str = Field(min_length=1, max_length=120)
    clave: str | None = Field(default=None, max_length=60)


class ItemUpdateIn(_ItemFields):
    nombre: str | None = Field(default=None, min_length=1, max_length=120)


def _slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    slug = re.sub(r"[^\w\s-]", "", ascii_text.lower()).strip()
    return re.sub(r"[-\s]+", "-", slug)[:55] or "opcion"


def _price(value) -> Decimal:
    amount = D(value)
    if amount < 0:
        raise AppError("El precio no puede ser negativo.", details={"fields": {"precioextra": ">= 0"}})
    return quantize2(amount)


def _serialize(item: CatalogoDescriptivo, category: str) -> dict:
    return {
        "id": item.riddescriptivo,
        "categoria": category,
        "clave": item.clave,
        "nombre": item.nombreitem,
        "valorhex": item.valorhex,
        "icono": item.icono,
        "valornumerico": item.valornumerico,
        "precioextra": to_number(item.precioextra),
        "orden": item.orden,
        "activo": item.activo,
        "image_url": item.imageurl,
    }


def _visible_items(maestro: CatalogoMaestro) -> list[dict]:
    admin = is_authenticated()
    category = catalog.canonical_name(maestro.nombrecatalogo)
    items = sorted(maestro.items, key=lambda i: (i.orden, i.nombreitem))
    return [_serialize(i, category) for i in items if admin or i.activo]


@bp.route("/api/catalogos", methods=["GET"])
def get_all():
    """Objeto {catálogo: [opciones]}. Sin sesión solo salen las opciones activas."""
    maestros = db.session.scalars(
        select(CatalogoMaestro)
        .options(selectinload(CatalogoMaestro.items))
        .order_by(CatalogoMaestro.ridcatalogo)
    ).all()
    result: dict[str, list[dict]] = {}
    for maestro in maestros:
        name = catalog.canonical_name(maestro.nombrecatalogo)
        result.setdefault(name, []).extend(_visible_items(maestro))
    return jsonify(result)


@bp.route("/api/catalogos/<name>", methods=["GET"])
def get_one(name: str):
    maestro = catalog.find_catalog(name[:100])
    return jsonify(_visible_items(maestro) if maestro else [])


@bp.route("/api/catalogos/<name>", methods=["POST"])
@login_required
def create_item(name: str):
    canonical = catalog.canonical_name(name[:100])
    data = parse_body(ItemCreateIn)
    maestro = catalog.find_catalog(canonical)
    if maestro is None:
        if canonical not in catalog.KNOWN_CATALOGS:
            raise AppError("Ese catálogo no existe.", code="NOT_FOUND")
        maestro = CatalogoMaestro(nombrecatalogo=canonical, descripcion=f"Catálogo de {canonical}")
        db.session.add(maestro)
        db.session.flush()

    base = _slugify(data.clave or data.nombre)
    key, counter = base, 1
    while db.session.scalar(
        select(CatalogoDescriptivo.riddescriptivo).where(
            CatalogoDescriptivo.ridcatalogo == maestro.ridcatalogo, CatalogoDescriptivo.clave == key
        )
    ):
        key = f"{base}-{counter}"
        counter += 1

    item = CatalogoDescriptivo(
        ridcatalogo=maestro.ridcatalogo,
        clave=key,
        nombreitem=data.nombre,
        valorhex=data.valorhex,
        icono=data.icono,
        valornumerico=data.valornumerico,
        precioextra=_price(data.precioextra or 0),
        orden=data.orden or 0,
        activo=True if data.activo is None else data.activo,
        imageurl=data.image_url,
    )
    db.session.add(item)
    db.session.commit()
    return jsonify(_serialize(item, canonical)), 201


def _item_or_404(item_id: int) -> CatalogoDescriptivo:
    item = db.session.get(CatalogoDescriptivo, item_id) if item_id <= 2_147_483_647 else None
    if item is None:
        raise AppError("Elemento no encontrado.", code="NOT_FOUND")
    return item


@bp.route("/api/catalogos/items/<int:item_id>", methods=["PUT", "PATCH"])
@login_required
def update_item(item_id: int):
    item = _item_or_404(item_id)
    changes = parse_body(ItemUpdateIn).model_dump(exclude_unset=True)
    columns = {"nombre": "nombreitem", "image_url": "imageurl"}
    for field, value in changes.items():
        if field == "precioextra":
            value = _price(value or 0)
        elif value is None and field in ("nombre", "orden", "activo"):
            continue
        setattr(item, columns.get(field, field), value)
    db.session.commit()
    return jsonify(_serialize(item, catalog.canonical_name(item.catalogo.nombrecatalogo)))


@bp.route("/api/catalogos/items/<int:item_id>", methods=["DELETE"])
@login_required
def delete_item(item_id: int):
    """Desactiva (nunca borra): los pedidos pasados siguen apuntando a la opción."""
    item = _item_or_404(item_id)
    item.activo = False
    db.session.commit()
    return jsonify({"ok": True, "mensaje": "Elemento desactivado con éxito."})
