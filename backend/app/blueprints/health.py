"""GET /api/health."""

from __future__ import annotations

from flask import Blueprint, jsonify
from sqlalchemy import text

from ..extensions import db

bp = Blueprint("health", __name__)

APP_VERSION = "0.1.0"


@bp.route("/api/health", methods=["GET"])
def health():
    try:
        db.session.execute(text("SELECT 1"))
        db_status = "ok"
    except Exception:  # noqa: BLE001 - el health check reporta cualquier falla de BD
        db_status = "error"

    status_code = 200 if db_status == "ok" else 503
    return (
        jsonify(status="ok" if db_status == "ok" else "error", db=db_status, version=APP_VERSION),
        status_code,
    )
