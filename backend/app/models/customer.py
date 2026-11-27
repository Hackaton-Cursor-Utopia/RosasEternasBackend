"""Modelo Sujeto (v2.2): clientes, usuarios y empleados."""

from __future__ import annotations

from ..extensions import db
from ..timeutil import utcnow


class Sujeto(db.Model):
    __tablename__ = "sujetos"

    ridsujeto = db.Column(db.Integer, primary_key=True)
    nombrecompleto = db.Column(db.String(150), nullable=False)
    telefono = db.Column(db.String(10), unique=True, nullable=True)
    email = db.Column(db.String(150), nullable=True)
    aceptawhatsapp = db.Column(db.Boolean, nullable=False, default=False)
    fechaconsentimientowa = db.Column(db.DateTime(timezone=True), nullable=True)
    notas = db.Column(db.Text, nullable=True)
    fecharegistro = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow)
    actualizadoen = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)

    # Alias de compatibilidad
    @property
    def id(self) -> int:
        return self.ridsujeto

    @property
    def name(self) -> str:
        return self.nombrecompleto

    @property
    def phone(self) -> str | None:
        return self.telefono


# Alias
Customer = Sujeto
