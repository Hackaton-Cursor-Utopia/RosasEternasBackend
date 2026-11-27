"""Modelo Producto y ProductoAtributo (v2.2): catálogo y ramos."""

from __future__ import annotations

from ..extensions import db
from ..timeutil import utcnow


class Producto(db.Model):
    __tablename__ = "productos"
    __table_args__ = (
        db.CheckConstraint("stock >= 0", name="ck_productos_stock_non_negative"),
        db.CheckConstraint("preciosiniva >= 0", name="ck_productos_precio_non_negative"),
        db.Index("ix_productos_activo_nombre", "activo", "nombreramo"),
    )

    ridproducto = db.Column(db.Integer, primary_key=True)
    sku = db.Column(db.String(30), unique=True, nullable=False)
    nombreramo = db.Column(db.String(150), nullable=False)
    descripcion = db.Column(db.Text, nullable=True)
    tipo = db.Column(db.String(20), nullable=False, default="Arreglo")
    categoria = db.Column(db.String(60), nullable=False, default="Ramos")
    ridocasion = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"), nullable=True)
    ridcoleccion = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"), nullable=True)
    color = db.Column(db.String(60), nullable=True)
    cantidadrosas = db.Column(db.Integer, nullable=False, default=0)
    stock = db.Column(db.Integer, nullable=False, default=0)
    badge = db.Column(db.String(40), nullable=True)
    imageurl = db.Column(db.Text, nullable=True)
    preciosiniva = db.Column(db.Numeric(12, 2), nullable=False)
    tasaiva = db.Column(db.Numeric(5, 4), nullable=False, default="0.1600")
    montoanticiposugerido = db.Column(db.Numeric(12, 2), nullable=True)
    estemporada = db.Column(db.Boolean, nullable=False, default=False)
    activo = db.Column(db.Boolean, nullable=False, default=True)
    creadoen = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    actualizadoen = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    atributos = db.relationship("ProductoAtributo", backref="producto", lazy="selectin")

    # Compatibilidad con v1
    @property
    def id(self) -> int:
        return self.ridproducto

    @property
    def name(self) -> str:
        return self.nombreramo

    @name.setter
    def name(self, val: str):
        self.nombreramo = val

    @property
    def price_net(self):
        return self.preciosiniva

    @price_net.setter
    def price_net(self, val):
        self.preciosiniva = val

    @property
    def tax_rate(self):
        return self.tasaiva

    @tax_rate.setter
    def tax_rate(self, val):
        self.tasaiva = val

    @property
    def is_active(self) -> bool:
        return self.activo

    @is_active.setter
    def is_active(self, val: bool):
        self.activo = val

    @property
    def is_seasonal(self) -> bool:
        return self.estemporada

    @is_seasonal.setter
    def is_seasonal(self, val: bool):
        self.estemporada = val

    @property
    def image_url(self) -> str | None:
        return self.imageurl

    @image_url.setter
    def image_url(self, val: str | None):
        self.imageurl = val

    @property
    def created_at(self):
        return self.creadoen

    @property
    def updated_at(self):
        return self.actualizadoen


class ProductoAtributo(db.Model):
    __tablename__ = "productoatributos"

    ridproducto = db.Column(db.Integer, db.ForeignKey("productos.ridproducto"), primary_key=True)
    riddescriptivo = db.Column(db.Integer, db.ForeignKey("catalogodescriptivo.riddescriptivo"), primary_key=True)
    incluidoenprecio = db.Column(db.Boolean, nullable=False, default=False)


# Alias
Product = Producto
