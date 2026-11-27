"""Modelos Sucursal y Empleado (v2.2)."""

from __future__ import annotations

from ..extensions import db


class Sucursal(db.Model):
    __tablename__ = "sucursales"

    ridsucursal = db.Column(db.Integer, primary_key=True)
    nombre = db.Column(db.String(100), nullable=False)
    direccion = db.Column(db.Text, nullable=False)
    horario = db.Column(db.String(100), nullable=True)
    puntorecoleccion = db.Column(db.Boolean, nullable=False, default=True)
    activo = db.Column(db.Boolean, nullable=False, default=True)

    empleados = db.relationship("Empleado", backref="sucursal", lazy="selectin")

    @property
    def id(self) -> int:
        return self.ridsucursal


class Empleado(db.Model):
    __tablename__ = "empleados"

    ridempleado = db.Column(db.Integer, primary_key=True)
    ridsujeto = db.Column(db.Integer, db.ForeignKey("sujetos.ridsujeto"), nullable=False, unique=True)
    ridsucursal = db.Column(db.Integer, db.ForeignKey("sucursales.ridsucursal"), nullable=True)
    puesto = db.Column(db.String(80), nullable=False)
    activo = db.Column(db.Boolean, nullable=False, default=True)

    sujeto = db.relationship("Sujeto", backref=db.backref("empleado", uselist=False))

    @property
    def id(self) -> int:
        return self.ridempleado
