"""Blueprint de Catálogos Dinámicos (v2.2): Ocasiones, Colecciones, Listones, Papeles, Extras y Colores."""

from __future__ import annotations

import re
from decimal import Decimal
from flask import Blueprint, jsonify, request

from ..errors import AppError
from ..extensions import db
from ..models.catalogo import CatalogoDescriptivo, CatalogoMaestro

bp = Blueprint("catalogos", __name__)

CATALOGOS_BASE = {
    "ColoresRosas": [
        {"clave": "vino-tinto", "nombre": "Vino Tinto Real", "valorhex": "#6b1d2f"},
        {"clave": "rojo-carmin", "nombre": "Rojo Carmín", "valorhex": "#c81d25"},
        {"clave": "azul-rey", "nombre": "Azul Rey", "valorhex": "#1d4ed8"},
        {"clave": "rosa-pastel", "nombre": "Rosa Pastel", "valorhex": "#f4a6b8"},
        {"clave": "negro-satinado", "nombre": "Negro Satinado", "valorhex": "#1f1f1f"},
        {"clave": "morado-real", "nombre": "Morado Real", "valorhex": "#6d28d9"},
        {"clave": "blanco-perla", "nombre": "Blanco Puro", "valorhex": "#ffffff"},
        {"clave": "dorado-champan", "nombre": "Dorado Champán", "valorhex": "#d4af37"},
    ],
    "Listones": [
        {"clave": "vino-tinto", "nombre": "Vino Tinto", "valorhex": "#6b1d2f"},
        {"clave": "rojo-carmin", "nombre": "Rojo Carmín", "valorhex": "#c81d25"},
        {"clave": "azul-rey", "nombre": "Azul Rey", "valorhex": "#1d4ed8"},
        {"clave": "rosa-pastel", "nombre": "Rosa Pastel", "valorhex": "#f4a6b8"},
        {"clave": "negro-satinado", "nombre": "Negro Satinado", "valorhex": "#1f1f1f"},
        {"clave": "morado", "nombre": "Morado Real", "valorhex": "#6d28d9"},
        {"clave": "blanco-perla", "nombre": "Blanco Puro", "valorhex": "#ffffff"},
        {"clave": "dorado-champan", "nombre": "Dorado Champán", "valorhex": "#d4af37"},
    ],
    "Papeles": [
        {"clave": "marfil", "nombre": "Traslúcido Marfil", "valorhex": "#f5efe6", "precioextra": 0},
        {"clave": "negro", "nombre": "Negro Imperial", "valorhex": "#18181b", "precioextra": 0},
        {"clave": "rosa", "nombre": "Rosa Blush", "valorhex": "#fbcfe8", "precioextra": 0},
        {"clave": "morado", "nombre": "Morado Imperial", "valorhex": "#581c87", "precioextra": 0},
        {"clave": "dorado", "nombre": "Dorado Champán", "valorhex": "#d4af37", "precioextra": 0},
    ],
    "Extras": [
        {"clave": "perlas", "nombre": "Corona de Perlas Artesanal", "precioextra": 150, "icono": "flare"},
        {"clave": "mariposas", "nombre": "Mariposas Doradas 3D", "precioextra": 90, "icono": "auto_awesome"},
        {"clave": "led", "nombre": "Guía de Micro LED Cálida", "precioextra": 120, "icono": "lightbulb"},
    ],
    "Ocasiones": [
        {"clave": "todas", "nombre": "Todas", "icono": "arrow_back_ios_new"},
        {"clave": "san-valentin", "nombre": "San Valentín", "icono": "favorite"},
        {"clave": "navidad", "nombre": "Navidad", "icono": "forest"},
        {"clave": "aniversarios", "nombre": "Aniversarios", "icono": "celebration"},
        {"clave": "cumpleanos", "nombre": "Cumpleaños", "icono": "cake"},
    ],
    "Colecciones": [
        {"clave": "clasicos", "nombre": "Clásicos Eternos"},
        {"clave": "gigantes", "nombre": "Ramos Gigantes"},
        {"clave": "cajas", "nombre": "Cajas Acrílicas"},
        {"clave": "coreanos", "nombre": "Toques Coreanos"},
    ],
}


def _slugify(text: str) -> str:
    slug = re.sub(r"[^\w\s-]", "", text.lower()).strip()
    return re.sub(r"[-\s]+", "-", slug)


def _serialize_item(item: CatalogoDescriptivo, cat_nombre: str = "") -> dict:
    return {
        "id": item.riddescriptivo,
        "categoria": cat_nombre or (item.catalogo.nombrecatalogo if item.catalogo else ""),
        "clave": item.clave,
        "nombre": item.nombreitem,
        "valorhex": item.valorhex,
        "icono": item.icono,
        "valornumerico": item.valornumerico,
        "precioextra": float(item.precioextra or 0),
        "orden": item.orden,
        "activo": item.activo,
    }


def _asegurar_catalogos_base():
    """Inicializa categorías maestras y valores estándar si no existen aún en la base de datos."""
    for nombre_cat, items in CATALOGOS_BASE.items():
        cat = CatalogoMaestro.query.filter_by(nombrecatalogo=nombre_cat).first()
        if not cat:
            cat = CatalogoMaestro(nombrecatalogo=nombre_cat, descripcion=f"Catálogo de {nombre_cat}")
            db.session.add(cat)
            db.session.flush()

        for idx, it in enumerate(items):
            existe = CatalogoDescriptivo.query.filter_by(ridcatalogo=cat.ridcatalogo, clave=it["clave"]).first()
            if not existe:
                nuevo = CatalogoDescriptivo(
                    ridcatalogo=cat.ridcatalogo,
                    clave=it["clave"],
                    nombreitem=it["nombre"],
                    valorhex=it.get("valorhex"),
                    icono=it.get("icono"),
                    valornumerico=it.get("valornumerico"),
                    precioextra=Decimal(str(it.get("precioextra", 0))),
                    orden=idx,
                    activo=True,
                )
                db.session.add(nuevo)
    db.session.commit()


@bp.route("/api/catalogos", methods=["GET"])
def get_all_catalogos():
    """Devuelve todos los catálogos agrupados por categoría."""
    # Verificar si ya existen catálogos, si no inicializarlos
    if CatalogoMaestro.query.count() == 0:
        _asegurar_catalogos_base()

    maestros = CatalogoMaestro.query.all()
    resultado: dict[str, list[dict]] = {}

    for cat in maestros:
        items = (
            CatalogoDescriptivo.query.filter_by(ridcatalogo=cat.ridcatalogo)
            .order_by(CatalogoDescriptivo.orden, CatalogoDescriptivo.nombreitem)
            .all()
        )
        resultado[cat.nombrecatalogo] = [_serialize_item(it, cat.nombrecatalogo) for it in items]

    return jsonify(resultado)


@bp.route("/api/catalogos/<nombre_catalogo>", methods=["GET"])
def get_catalogo_by_name(nombre_catalogo: str):
    cat = CatalogoMaestro.query.filter(CatalogoMaestro.nombrecatalogo.ilike(nombre_catalogo)).first()
    if not cat:
        return jsonify([])

    items = (
        CatalogoDescriptivo.query.filter_by(ridcatalogo=cat.ridcatalogo)
        .order_by(CatalogoDescriptivo.orden, CatalogoDescriptivo.nombreitem)
        .all()
    )
    return jsonify([_serialize_item(it, cat.nombrecatalogo) for it in items])


@bp.route("/api/catalogos/<nombre_catalogo>", methods=["POST"])
def post_item_catalogo(nombre_catalogo: str):
    """Permite al administrador agregar un nuevo color, papel, listón o extra."""
    cat = CatalogoMaestro.query.filter(CatalogoMaestro.nombrecatalogo.ilike(nombre_catalogo)).first()
    if not cat:
        cat = CatalogoMaestro(nombrecatalogo=nombre_catalogo, descripcion=f"Catálogo de {nombre_catalogo}")
        db.session.add(cat)
        db.session.flush()

    data = request.get_json(force=True, silent=True) or {}
    nombre = str(data.get("nombre") or "").strip()
    if not nombre:
        raise AppError("El nombre del elemento es requerido.", status=400, code="VALIDATION_ERROR")

    clave = str(data.get("clave") or _slugify(nombre))
    # Asegurar unicidad de clave en este catálogo
    base_clave = clave
    counter = 1
    while CatalogoDescriptivo.query.filter_by(ridcatalogo=cat.ridcatalogo, clave=clave).first():
        clave = f"{base_clave}-{counter}"
        counter += 1

    precio_extra = Decimal(str(data.get("precioextra") or data.get("precioExtra") or 0))

    item = CatalogoDescriptivo(
        ridcatalogo=cat.ridcatalogo,
        clave=clave,
        nombreitem=nombre,
        valorhex=data.get("valorhex") or data.get("hex"),
        icono=data.get("icono") or data.get("icon"),
        valornumerico=data.get("valornumerico"),
        precioextra=precio_extra,
        orden=int(data.get("orden") or 0),
        activo=bool(data.get("activo", True)),
    )
    db.session.add(item)
    db.session.commit()

    return jsonify(_serialize_item(item, cat.nombrecatalogo)), 201


@bp.route("/api/catalogos/items/<int:item_id>", methods=["PUT", "PATCH"])
def update_item_catalogo(item_id: int):
    """Actualiza propiedades o activa/pausa un elemento del catálogo."""
    item = db.session.get(CatalogoDescriptivo, item_id)
    if not item:
        raise AppError("Elemento no encontrado.", status=404, code="NOT_FOUND")

    data = request.get_json(force=True, silent=True) or {}
    if "nombre" in data:
        item.nombreitem = str(data["nombre"]).strip()
    if "valorhex" in data or "hex" in data:
        item.valorhex = data.get("valorhex") or data.get("hex")
    if "icono" in data or "icon" in data:
        item.icono = data.get("icono") or data.get("icon")
    if "precioextra" in data or "precioExtra" in data:
        item.precioextra = Decimal(str(data.get("precioextra") or data.get("precioExtra") or 0))
    if "valornumerico" in data:
        item.valornumerico = data.get("valornumerico")
    if "activo" in data:
        item.activo = bool(data["activo"])
    if "orden" in data:
        item.orden = int(data["orden"])

    db.session.commit()
    return jsonify(_serialize_item(item))


@bp.route("/api/catalogos/items/<int:item_id>", methods=["DELETE"])
def delete_item_catalogo(item_id: int):
    """Desactiva o elimina un elemento del catálogo."""
    item = db.session.get(CatalogoDescriptivo, item_id)
    if not item:
        raise AppError("Elemento no encontrado.", status=404, code="NOT_FOUND")

    # Soft delete por defecto para preservar historial de pedidos
    item.activo = False
    db.session.commit()
    return jsonify({"ok": True, "mensaje": "Elemento desactivado con éxito."})
