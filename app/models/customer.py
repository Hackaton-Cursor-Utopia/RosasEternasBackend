"""sujetos: clientes, usuarios y empleados."""

from __future__ import annotations

from ..extensions import db
from ._base import flag, pk, timestamp


class Sujeto(db.Model):
    __tablename__ = "sujetos"
    __table_args__ = (db.UniqueConstraint("telefono", name="ux_sujetos_telefono"),)

    ridsujeto = pk()
    nombrecompleto = db.Column(db.String(150), nullable=False)
    telefono = db.Column(db.String(10))
    email = db.Column(db.String(150))
    aceptawhatsapp = flag(False)
    fechaconsentimientowa = timestamp()
    notas = db.Column(db.Text)
    fecharegistro = timestamp(auto=True)
    actualizadoen = timestamp(auto=True, on_update=True)
