"""Resumen del panel: un solo GET de solo lectura, con la sesión de Miguel."""

from __future__ import annotations

from flask import Blueprint, jsonify

from ..security import login_required
from ..services.dashboard import build_dashboard

bp = Blueprint("dashboard", __name__)


@bp.route("/api/dashboard", methods=["GET"])
@login_required
def summary():
    return jsonify(build_dashboard())
