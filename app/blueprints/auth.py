"""Login, logout, me (D2). Contraseña con hash, cookie HttpOnly y límite de
intentos por IP (Flask-Limiter) y por cuenta (usuarios.intentosfallidos).

El bloqueo por cuenta no aplica a un equipo donde ya se inició sesión (cookie
firmada "de equipo conocido"): así un tercero que falle a propósito no deja
fuera a Miguel. Cambiar la contraseña invalida esa cookie.
"""

from __future__ import annotations

import hashlib
from datetime import timedelta

from flask import Blueprint, current_app, jsonify, request, session
from itsdangerous import BadData, URLSafeTimedSerializer
from sqlalchemy import select
from werkzeug.security import check_password_hash, generate_password_hash

from ..errors import AppError
from ..extensions import db, limiter
from ..http import parse_body
from ..models import Usuario
from ..schemas.auth import LoginIn
from ..security import current_user, login_required
from ..timeutil import utcnow

bp = Blueprint("auth", __name__)

# Para que un usuario inexistente tarde lo mismo que una contraseña equivocada.
_DUMMY_HASH = generate_password_hash("usuario-inexistente")


DEVICE_COOKIE = "rosas_device"
DEVICE_COOKIE_AGE = timedelta(days=180)


def _device_signer() -> URLSafeTimedSerializer:
    return URLSafeTimedSerializer(current_app.config["SECRET_KEY"], salt="rosas-device")


def _device_data(user: Usuario) -> dict:
    return {"u": user.ridusuario, "h": hashlib.sha256(user.passwordhash.encode()).hexdigest()[:16]}


def _known_device(user: Usuario) -> bool:
    token = request.cookies.get(DEVICE_COOKIE)
    if not token:
        return False
    try:
        data = _device_signer().loads(token, max_age=int(DEVICE_COOKIE_AGE.total_seconds()))
    except BadData:
        return False
    return data == _device_data(user)


def _serialize(user: Usuario) -> dict:
    return {
        "id": user.ridusuario,
        "username": user.username,
        "name": user.sujeto.nombrecompleto,
        "role": user.rol,
    }


def _check_password(user: Usuario | None, password: str) -> bool:
    try:
        return check_password_hash(user.passwordhash if user else _DUMMY_HASH, password)
    except ValueError:  # hash con formato desconocido
        return False


@bp.route("/api/auth/login", methods=["POST"])
@limiter.limit("5 per minute;20 per hour")
def login():
    payload = parse_body(LoginIn)
    user = db.session.scalar(select(Usuario).where(Usuario.username == payload.username).with_for_update())
    # Mensaje genérico siempre: no se distingue "no existe", "mal" o "bloqueado" (D2).
    invalid = AppError("Usuario o contraseña incorrectos.", code="INVALID_CREDENTIALS")

    now = utcnow()
    known = user is not None and _known_device(user)
    locked = bool(user and user.bloqueadohasta and user.bloqueadohasta > now)
    valid = _check_password(user, payload.password)
    if user is None or (locked and not known) or not user.activo:
        raise invalid
    if not valid:
        if known:  # sus errores no bloquean la cuenta; queda el límite por IP
            raise invalid
        user.intentosfallidos += 1
        if user.intentosfallidos >= current_app.config["LOGIN_MAX_FAILURES"]:
            user.bloqueadohasta = now + timedelta(minutes=current_app.config["LOGIN_LOCK_MINUTES"])
            user.intentosfallidos = 0
        db.session.commit()
        raise invalid

    session.clear()
    session["uid"] = user.ridusuario
    session.permanent = True
    if not locked:  # entrar desde un equipo conocido no levanta el bloqueo a otros
        user.intentosfallidos = 0
        user.bloqueadohasta = None
    user.ultimoacceso = now
    db.session.commit()
    response = jsonify(user=_serialize(user))
    response.set_cookie(
        DEVICE_COOKIE,
        _device_signer().dumps(_device_data(user)),
        max_age=DEVICE_COOKIE_AGE,
        path="/api/auth/login",
        httponly=True,
        secure=current_app.config["SESSION_COOKIE_SECURE"],
        samesite="Lax",
    )
    return response, 200


@bp.route("/api/auth/logout", methods=["POST"])
@login_required
def logout():
    session.clear()
    return "", 204


@bp.route("/api/auth/me", methods=["GET"])
@login_required
def me():
    return jsonify(user=_serialize(current_user())), 200
