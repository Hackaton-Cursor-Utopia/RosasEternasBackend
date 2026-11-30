"""catalogomaestro y catalogodescriptivo."""

from __future__ import annotations

from ..extensions import db
from ._base import flag, money, pk


class CatalogoMaestro(db.Model):
    __tablename__ = "catalogomaestro"
    __table_args__ = (db.UniqueConstraint("nombrecatalogo", name="catalogomaestro_nombrecatalogo_key"),)

    ridcatalogo = pk()
    nombrecatalogo = db.Column(db.String(100), nullable=False)
    descripcion = db.Column(db.Text)

    items = db.relationship("CatalogoDescriptivo", back_populates="catalogo")


class CatalogoDescriptivo(db.Model):
    __tablename__ = "catalogodescriptivo"
    __table_args__ = (db.UniqueConstraint("ridcatalogo", "clave", name="ux_catalogodescriptivo_clave"),)

    riddescriptivo = pk()
    ridcatalogo = db.Column(db.Integer, db.ForeignKey("catalogomaestro.ridcatalogo"), nullable=False)
    clave = db.Column(db.String(60), nullable=False)
    nombreitem = db.Column(db.String(120), nullable=False)
    valorhex = db.Column(db.String(7))
    icono = db.Column(db.String(60))
    valornumerico = db.Column(db.Integer)
    precioextra = money(default=0)  # sin IVA
    orden = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    activo = flag(True)
    imageurl = db.Column(db.Text)

    catalogo = db.relationship("CatalogoMaestro", back_populates="items")
