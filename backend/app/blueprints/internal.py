"""POST /api/internal/reconcile (protegido por X-Internal-Token). Pendiente: paso 3.3."""

from __future__ import annotations

from flask import Blueprint

bp = Blueprint("internal", __name__)
