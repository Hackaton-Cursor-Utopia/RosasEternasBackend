"""sucursales y empleados."""

from __future__ import annotations

from ..extensions import db
from ._base import flag, pk


class Sucursal(db.Model):
    __tablename__ = "sucursales"

    ridsucursal = pk()
    nombre = db.Column(db.String(100), nullable=False)
    direccion = db.Column(db.Text, nullable=False)
    horario = db.Column(db.String(100))
    puntorecoleccion = flag(True)
    activo = flag(True)


class Empleado(db.Model):
    __tablename__ = "empleados"
    __table_args__ = (db.UniqueConstraint("ridsujeto", name="ux_empleados_sujeto"),)

    ridempleado = pk()
    ridsujeto = db.Column(db.Integer, db.ForeignKey("sujetos.ridsujeto"), nullable=False)
    ridsucursal = db.Column(db.Integer, db.ForeignKey("sucursales.ridsucursal"))
    puesto = db.Column(db.String(80), nullable=False)
    activo = flag(True)

    sujeto = db.relationship("Sujeto")
