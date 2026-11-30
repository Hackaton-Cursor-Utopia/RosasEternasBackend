"""productos y productoatributos."""

from __future__ import annotations

from ..extensions import db
from ._base import flag, money, pk, timestamp


class Producto(db.Model):
    __tablename__ = "productos"
    __table_args__ = (
        db.UniqueConstraint("sku", name="ux_productos_sku"),
        db.Index("ix_productos_activo_nombre", "activo", "nombreramo"),
    )

    ridproducto = pk()
    sku = db.Column(db.String(30), nullable=False)
    nombreramo = db.Column(db.String(150), nullable=False)
    descripcion = db.Column(db.Text)
    tipo = db.Column(db.String(20), nullable=False, default="Arreglo", server_default="Arreglo")
    categoria = db.Column(db.String(60), nullable=False, default="Ramos", server_default="Ramos")
    ridocasion = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"))
    ridcoleccion = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"))
    color = db.Column(db.String(60))
    cantidadrosas = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    stock = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    badge = db.Column(db.String(40))
    imageurl = db.Column(db.Text)
    preciosiniva = money()
    tasaiva = db.Column(db.Numeric(5, 4), nullable=False, default="0.1600", server_default="0.1600")
    montoanticiposugerido = money(nullable=True)
    estemporada = flag(False)
    activo = flag(True)
    creadoen = timestamp(auto=True)
    actualizadoen = timestamp(auto=True, on_update=True)

    ocasion = db.relationship("CatalogoDescriptivo", foreign_keys=[ridocasion])
    coleccion = db.relationship("CatalogoDescriptivo", foreign_keys=[ridcoleccion])


class ProductoAtributo(db.Model):
    __tablename__ = "productoatributos"

    ridproducto = db.Column(db.Integer, db.ForeignKey("productos.ridproducto"), primary_key=True)
    riddescriptivo = db.Column(
        db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"), primary_key=True
    )
    incluidoenprecio = flag(False)
