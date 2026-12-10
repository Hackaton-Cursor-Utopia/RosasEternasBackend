"""Login, logout, me (D2, endpoints #2-4)."""

from __future__ import annotations

from flask import Blueprint, jsonify, request, session
from werkzeug.security import check_password_hash

from ..errors import AppError
from ..extensions import db, limiter
from ..models.user import User
from ..schemas.auth import LoginIn
from ..security import login_required
from ..timeutil import utcnow

bp = Blueprint("auth", __name__)


@bp.route("/api/auth/login", methods=["POST"])
@limiter.limit("5 per minute;20 per hour")
def login():
    payload = LoginIn.model_validate(request.get_json(force=True, silent=False) or {})
    user = User.query.filter_by(username=payload.username).first()

    # Mensaje genérico siempre: no se distingue "no existe" de "contraseña mal" (D2).
    if user is None or not user.is_active or not check_password_hash(user.password_hash, payload.password):
        raise AppError("Usuario o contraseña incorrectos.", status=401, code="INVALID_CREDENTIALS")

    session.clear()
    session["uid"] = user.id
    session.permanent = True
    user.last_login_at = utcnow()
    db.session.commit()

    return jsonify(user={"id": user.id, "username": user.username}), 200


@bp.route("/api/auth/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return "", 204


@bp.route("/api/auth/me", methods=["GET"])
@login_required
def me():
    user = db.session.get(User, session["uid"])
    if user is None:
        session.clear()
        raise AppError("Inicia sesión para continuar.", status=401, code="UNAUTHENTICATED")
    return jsonify(user={"id": user.id, "username": user.username}), 200
