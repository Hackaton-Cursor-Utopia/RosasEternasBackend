"""Modelos CatalogoMaestro y CatalogoDescriptivo (v2.2)."""

from __future__ import annotations

from ..extensions import db


class CatalogoMaestro(db.Model):
    __tablename__ = "catalogomaestro"

    ridcatalogo = db.Column(db.Integer, primary_key=True)
    nombrecatalogo = db.Column(db.String(100), unique=True, nullable=False)
    descripcion = db.Column(db.Text, nullable=True)

    items = db.relationship("CatalogoDescriptivo", backref="catalogo", lazy="selectin")


class CatalogoDescriptivo(db.Model):
    __tablename__ = "catalogodescriptivo"
    __table_args__ = (
        db.UniqueConstraint("ridcatalogo", "clave", name="ux_catalogodescriptivo_clave"),
    )

    riddescriptivo = db.Column(db.Integer, primary_key=True)
    ridcatalogo = db.Column(db.Integer, db.ForeignKey("catalogomaestro.ridcatalogo"), nullable=False)
    clave = db.Column(db.String(60), nullable=False)
    nombreitem = db.Column(db.String(120), nullable=False)
    valorhex = db.Column(db.String(7), nullable=True)
    icono = db.Column(db.String(60), nullable=True)
    valornumerico = db.Column(db.Integer, nullable=True)
    precioextra = db.Column(db.Numeric(12, 2), nullable=False, default=0)
    orden = db.Column(db.Integer, nullable=False, default=0)
    activo = db.Column(db.Boolean, nullable=False, default=True)
