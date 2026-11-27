"""Modelo Usuario (v2.2): usuarios del sistema con roles Admin y Vendedor."""

from __future__ import annotations

from ..extensions import db
from ..timeutil import utcnow


class Usuario(db.Model):
    __tablename__ = "usuarios"

    ridusuario = db.Column(db.Integer, primary_key=True)
    ridsujeto = db.Column(db.Integer, db.ForeignKey("sujetos.ridsujeto"), nullable=False, unique=True)
    username = db.Column(db.String(60), unique=True, nullable=False)
    passwordhash = db.Column(db.Text, nullable=False)
    rol = db.Column(db.String(20), nullable=False, default="Vendedor")
    activo = db.Column(db.Boolean, nullable=False, default=True, server_default="true")
    intentosfallidos = db.Column(db.Integer, nullable=False, default=0, server_default="0")
    bloqueadohasta = db.Column(db.DateTime(timezone=True), nullable=True)
    ultimoacceso = db.Column(db.DateTime(timezone=True), nullable=True)

    sujeto = db.relationship("Sujeto", backref=db.backref("usuario", uselist=False))

    # Alias de compatibilidad con v1
    @property
    def id(self) -> int:
        return self.ridusuario

    @property
    def password_hash(self) -> str:
        return self.passwordhash

    @password_hash.setter
    def password_hash(self, val: str):
        self.passwordhash = val

    @property
    def is_active(self) -> bool:
        return self.activo

    @is_active.setter
    def is_active(self, val: bool):
        self.activo = val

    @property
    def last_login_at(self):
        return self.ultimoacceso

    @last_login_at.setter
    def last_login_at(self, val):
        self.ultimoacceso = val


# Alias
User = Usuario
