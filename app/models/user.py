"""usuarios: acceso al panel del vendedor."""

from __future__ import annotations

from ..extensions import db
from ._base import flag, pk, timestamp

ROLES = ("Admin", "Vendedor")


class Usuario(db.Model):
    __tablename__ = "usuarios"
    __table_args__ = (
        db.UniqueConstraint("username", name="ux_usuarios_username"),
        db.UniqueConstraint("ridsujeto", name="ux_usuarios_sujeto"),
    )

    ridusuario = pk()
    ridsujeto = db.Column(db.Integer, db.ForeignKey("sujetos.ridsujeto"), nullable=False)
    username = db.Column(db.String(60), nullable=False)
    passwordhash = db.Column(db.Text, nullable=False)
    rol = db.Column(db.String(20), nullable=False, default="Vendedor", server_default="Vendedor")
    activo = flag(True)
    intentosfallidos = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    bloqueadohasta = timestamp()
    ultimoacceso = timestamp()

    sujeto = db.relationship("Sujeto")
