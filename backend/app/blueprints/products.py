"""CRUD de productos + POST /api/uploads/image (v2.2)."""

from __future__ import annotations

import os
import uuid
from pathlib import Path
from flask import Blueprint, current_app, jsonify, request, send_from_directory

from ..errors import AppError
from ..extensions import db
from ..integrations import storage
from ..models.product import Producto, Product
from ..timeutil import utcnow

bp = Blueprint("products", __name__)

UPLOAD_FOLDER = Path(__file__).resolve().parent.parent / "static" / "uploads"


def _serialize_for_front(p: Producto) -> dict:
    precio_neto = float(p.preciosiniva)
    tasa_iva = float(p.tasaiva)
    precio_con_iva = round(precio_neto * (1 + tasa_iva), 2)
    anticipo = float(p.montoanticiposugerido) if p.montoanticiposugerido is not None else round(precio_con_iva / 2, 2)
    
    estado = "activo" if p.activo and p.stock > 0 else "agotado"
    badge = p.badge if (p.stock > 0 or not p.badge) else "Agotado"

    return {
        "id": str(p.ridproducto),
        "sku": p.sku,
        "nombre": p.nombreramo,
        "descripcion": p.descripcion or "",
        "tipo": "arreglo" if p.tipo == "Arreglo" else "producto",
        "categoria": p.categoria or "Ramos",
        "ocasion": "todas",
        "coleccion": "clasicos",
        "color": p.color or "Rojo Pasión",
        "piezas": p.cantidadrosas or 12,
        "stock": p.stock,
        "badge": badge,
        "image_url": p.imageurl,
        "estado": estado,
        "precioUnitario": precio_con_iva,
        "montoAnticipo": anticipo,
        "tasaIva": tasa_iva,
        "ivaIncluido": True,
        "creadoEn": p.creadoen.isoformat() if p.creadoen else "",
        "actualizadoEn": p.actualizadoen.isoformat() if p.actualizadoen else "",
    }


@bp.route("/api/products", methods=["GET"])
def list_products():
    """Catálogo público de productos accesible para la tienda y el panel."""
    query = Producto.query

    q = request.args.get("q")
    if q:
        query = query.filter(Producto.nombreramo.ilike(f"%{q}%"))

    active = request.args.get("active")
    if active is not None:
        query = query.filter(Producto.activo == (active.lower() in ("1", "true")))

    category = request.args.get("category")
    if category:
        query = query.filter(Producto.categoria == category)

    items = query.order_by(Producto.ridproducto.desc()).all()
    datos = [_serialize_for_front(p) for p in items]

    # Retorna tanto lista directa como objeto con clave datos para compatibilidad
    return jsonify(datos)


@bp.route("/api/products/<int:product_id>", methods=["GET"])
def get_product(product_id: int):
    prod = db.session.get(Producto, product_id)
    if not prod:
        raise AppError("Producto no encontrado.", status=404, code="NOT_FOUND")
    return jsonify(_serialize_for_front(prod))


@bp.route("/api/products", methods=["POST"])
def post_product():
    data = request.get_json(force=True, silent=True) or {}
    
    nombre = str(data.get("nombre") or "").strip()
    if not nombre:
        raise AppError("El nombre es requerido.", status=400, code="VALIDATION_ERROR")
    
    precio_con_iva = float(data.get("precioUnitario") or data.get("precio_unitario") or 0)
    tasa_iva = float(data.get("tasaIva") or 0.16)
    precio_sin_iva = round(precio_con_iva / (1 + tasa_iva), 2)
    
    sku = str(data.get("sku") or f"DE-{int(utcnow().timestamp())}")
    stock = int(data.get("stock") if data.get("stock") is not None else 6)
    estado = str(data.get("estado") or "activo")
    badge = data.get("badge") or ("Agotado" if estado == "agotado" or stock == 0 else None)
    
    nuevo = Producto(
        sku=sku,
        nombreramo=nombre,
        descripcion=data.get("descripcion", ""),
        tipo="Arreglo",
        categoria=data.get("categoria", "Ramos"),
        color=data.get("color", "Vino Tinto Real"),
        cantidadrosas=int(data.get("piezas") or 12),
        stock=stock if estado != "agotado" else 0,
        badge=badge,
        imageurl=data.get("image_url") or data.get("imagenUrl"),
        preciosiniva=precio_sin_iva,
        tasaiva=tasa_iva,
        montoanticiposugerido=round(precio_con_iva / 2, 2),
        activo=estado != "agotado",
    )
    
    db.session.add(nuevo)
    db.session.commit()
    return jsonify(_serialize_for_front(nuevo)), 201


@bp.route("/api/products/<int:product_id>", methods=["PUT"])
def put_product(product_id: int):
    prod = db.session.get(Producto, product_id)
    if not prod:
        raise AppError("Producto no encontrado.", status=404, code="NOT_FOUND")
        
    data = request.get_json(force=True, silent=True) or {}
    if "nombre" in data:
        prod.nombreramo = data["nombre"]
    if "descripcion" in data:
        prod.descripcion = data["descripcion"]
    if "precioUnitario" in data:
        precio_con_iva = float(data["precioUnitario"])
        prod.preciosiniva = round(precio_con_iva / (1 + float(prod.tasaiva)), 2)
    if "stock" in data:
        prod.stock = int(data["stock"])
    if "badge" in data:
        prod.badge = data["badge"]
    if "image_url" in data:
        prod.imageurl = data["image_url"]
    if "estado" in data:
        prod.activo = data["estado"] == "activo"
        if data["estado"] == "agotado":
            prod.stock = 0
            prod.badge = "Agotado"
            
    db.session.commit()
    return jsonify(_serialize_for_front(prod))


@bp.route("/api/uploads/image", methods=["POST"])
def upload_image():
    file = request.files.get("imagen")
    if not file:
        raise AppError("Selecciona una imagen.", status=400, code="VALIDATION_ERROR")

    # Intentar subir a Cloudflare R2 si está configurado
    if current_app.config.get("R2_ACCOUNT_ID") and current_app.config.get("R2_ACCESS_KEY_ID"):
        try:
            url = storage.upload_image(file)
            return jsonify(url=url), 201
        except Exception as exc:
            current_app.logger.warning("Fallo al subir a R2, guardando localmente: %s", exc)

    # Respaldo local
    UPLOAD_FOLDER.mkdir(parents=True, exist_ok=True)
    ext = file.filename.rsplit(".", 1)[-1].lower() if "." in file.filename else "webp"
    filename = f"{uuid.uuid4().hex}.{ext}"
    dest_path = UPLOAD_FOLDER / filename
    file.save(str(dest_path))
    
    url = f"/static/uploads/{filename}"
    return jsonify(url=url), 201


@bp.route("/static/uploads/<filename>")
def serve_upload(filename: str):
    return send_from_directory(UPLOAD_FOLDER, filename)
