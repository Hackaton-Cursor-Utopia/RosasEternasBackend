"""Catálogos (catalogomaestro / catalogodescriptivo): tarifas, extras y opciones."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import func, select

from ..errors import AppError
from ..extensions import db
from ..models import CatalogoDescriptivo, CatalogoMaestro

EXTRAS = "Extras"
TARIFFS = "TarifasPorRosa"
RIBBONS = "Listones"
PAPERS = "Papeles"
ROSE_COLORS = "ColoresRosas"
OCCASIONS = "Ocasiones"
COLLECTIONS = "Colecciones"

KNOWN_CATALOGS = (
    OCCASIONS,
    COLLECTIONS,
    ROSE_COLORS,
    RIBBONS,
    PAPERS,
    EXTRAS,
    TARIFFS,
    "CapasRamo",
)
# La v2.2 usaba "ColoresRosa"; la app (y el seed v2.3) usan "ColoresRosas".
_ALIASES = {"coloresrosa": ROSE_COLORS}


def canonical_name(name: str) -> str:
    lowered = name.strip().lower()
    if lowered in _ALIASES:
        return _ALIASES[lowered]
    return next((known for known in KNOWN_CATALOGS if known.lower() == lowered), name.strip())


def find_catalog(name: str) -> CatalogoMaestro | None:
    return db.session.scalar(
        select(CatalogoMaestro).where(func.lower(CatalogoMaestro.nombrecatalogo) == canonical_name(name).lower())
    )


def _items_query(catalog_name: str):
    return (
        select(CatalogoDescriptivo)
        .join(CatalogoMaestro)
        .where(CatalogoMaestro.nombrecatalogo == catalog_name)
    )


def tariff_tiers() -> list[tuple[int, Decimal]]:
    items = db.session.scalars(
        _items_query(TARIFFS).where(
            CatalogoDescriptivo.activo.is_(True), CatalogoDescriptivo.valornumerico.isnot(None)
        )
    ).all()
    return [(item.valornumerico, item.precioextra) for item in items]


def find_item(catalog_name: str, ref) -> CatalogoDescriptivo | None:
    """Busca una opción activa por id (int), clave o nombre (sin distinguir mayúsculas)."""
    if ref is None or ref == "":
        return None
    query = _items_query(catalog_name).where(CatalogoDescriptivo.activo.is_(True))
    if isinstance(ref, int):
        return db.session.scalar(query.where(CatalogoDescriptivo.riddescriptivo == ref))
    text = str(ref).strip().lower()
    return db.session.scalar(
        query.where(CatalogoDescriptivo.clave == text)
    ) or db.session.scalars(query.where(func.lower(CatalogoDescriptivo.nombreitem) == text)).first()


def require_item(catalog_name: str, ref) -> CatalogoDescriptivo:
    item = find_item(catalog_name, ref)
    if item is None:
        raise AppError(
            f"La opción '{ref}' no existe en el catálogo {catalog_name}.",
            details={"catalog": catalog_name, "value": ref},
        )
    return item
