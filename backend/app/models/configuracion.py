"""Modelo ConfiguracionNegocio (v2.2): variables globales del negocio."""

from __future__ import annotations

from ..extensions import db
from ..timeutil import utcnow


class ConfiguracionNegocio(db.Model):
    __tablename__ = "configuracionnegocio"

    clave = db.Column(db.String(60), primary_key=True)
    valor = db.Column(db.Text, nullable=False)
    actualizadoen = db.Column(db.DateTime(timezone=True), nullable=False, default=utcnow, onupdate=utcnow)
