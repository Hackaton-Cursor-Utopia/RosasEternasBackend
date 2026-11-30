"""POST /api/internal/reconcile, protegido por X-Internal-Token."""

from __future__ import annotations

import hmac

from flask import Blueprint, current_app, jsonify, request

from ..errors import AppError
from ..services.reconcile import reconcile

bp = Blueprint("internal", __name__)


@bp.route("/api/internal/reconcile", methods=["POST"])
def run_reconcile():
    expected = current_app.config.get("INTERNAL_TOKEN") or ""
    received = request.headers.get("X-Internal-Token", "")
    if not expected or not hmac.compare_digest(expected.encode(), received.encode()):
        raise AppError("Token interno inválido.", code="UNAUTHENTICATED")
    return jsonify(reconcile())
