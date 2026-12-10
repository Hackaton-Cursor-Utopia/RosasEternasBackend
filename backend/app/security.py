"""Cabeceras de seguridad, request_id, login_required y revisión de Origin (D2)."""

from __future__ import annotations

import uuid
from functools import wraps

from flask import Flask, Response, current_app, g, request, session

from .errors import AppError

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def login_required(view):
    """Decorador propio (D2): no hace falta Flask-Login para un solo usuario."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("uid"):
            raise AppError("Inicia sesión para continuar.", status=401, code="UNAUTHENTICATED")
        return view(*args, **kwargs)

    return wrapped


def register_security(app: Flask) -> None:
    @app.before_request
    def _assign_request_id() -> None:
        g.request_id = request.headers.get("X-Request-Id", uuid.uuid4().hex[:8])

    @app.before_request
    def _check_origin() -> None:
        # D2: segunda capa de CSRF (la primera es SameSite=Lax). Solo revisa
        # métodos que modifican datos, y solo si el cliente manda Origin.
        if request.method in _SAFE_METHODS:
            return
        app_origin = current_app.config.get("APP_ORIGIN")
        origin = request.headers.get("Origin")
        if app_origin and origin and origin != app_origin:
            raise AppError("Origen no permitido.", status=403, code="FORBIDDEN_ORIGIN")

    @app.after_request
    def _security_headers(response: Response) -> Response:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Request-Id"] = getattr(g, "request_id", "")
        if not app.debug and not app.testing:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        r2_public_url = app.config.get("R2_PUBLIC_URL", "")
        response.headers["Content-Security-Policy"] = (
            f"default-src 'self'; img-src 'self' data: {r2_public_url}".strip()
        )
        return response
