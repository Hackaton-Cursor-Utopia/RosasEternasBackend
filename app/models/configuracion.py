"""configuracionnegocio: valores del negocio (nunca secretos)."""

from __future__ import annotations

from ..extensions import db
from ._base import timestamp


class ConfiguracionNegocio(db.Model):
    __tablename__ = "configuracionnegocio"

    clave = db.Column(db.String(60), primary_key=True)
    valor = db.Column(db.Text, nullable=False)
    actualizadoen = timestamp(auto=True, on_update=True)
