"""Cabeceras de seguridad, request_id, login_required, Origin y logs (D2, D13)."""

from __future__ import annotations

import logging
import re
import time
import uuid
from functools import wraps

from flask import Flask, Response, current_app, g, request, session

from .errors import AppError

_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9-]{1,36}$")
_UPLOAD_ENDPOINTS = {"products.upload_image"}
# Se autentican con firma, no con cookie: la revisión de Origin no aplica.
_NO_ORIGIN_CHECK = {"webhooks.pey_webhook"}

request_log = logging.getLogger("rosas.request")


def current_user():
    """Usuario de la sesión (activo) o None. Se consulta una vez por petición."""
    if "current_user" not in g:
        g.current_user = None
        uid = session.get("uid")
        if uid:
            from .extensions import db
            from .models import Usuario

            user = db.session.get(Usuario, uid)
            if user is not None and user.activo:
                g.current_user = user
            else:
                session.clear()
    return g.current_user


def is_authenticated() -> bool:
    return current_user() is not None


def login_required(view):
    """Decorador propio (D2): no hace falta Flask-Login para un solo usuario."""

    @wraps(view)
    def wrapped(*args, **kwargs):
        if current_user() is None:
            raise AppError("Inicia sesión para continuar.", code="UNAUTHENTICATED")
        return view(*args, **kwargs)

    return wrapped


def allowed_origins(raw: str) -> set[str]:
    return {origin.strip().rstrip("/") for origin in (raw or "").split(",") if origin.strip()}


def mask_phone(phone: str | None) -> str | None:
    if not phone:
        return None
    return f"{phone[:2]}****{phone[-4:]}" if len(phone) >= 8 else "****"


def register_security(app: Flask) -> None:
    @app.before_request
    def _assign_request_id() -> None:
        g.started_at = time.monotonic()
        incoming = request.headers.get("X-Request-Id", "")
        g.request_id = incoming if _REQUEST_ID_RE.match(incoming) else uuid.uuid4().hex[:8]

    @app.before_request
    def _check_origin() -> None:
        # D2: segunda capa de CSRF (la primera es SameSite=Lax). Solo revisa
        # métodos que modifican datos, y solo si el cliente manda Origin (pey y
        # los scripts no lo mandan). Detrás del proxy de Vite el navegador sigue
        # mandando el Origin del dev server (http://localhost:5173).
        if request.method in _SAFE_METHODS or request.endpoint in _NO_ORIGIN_CHECK:
            return
        origins = allowed_origins(current_app.config.get("APP_ORIGIN", ""))
        origin = request.headers.get("Origin")
        if origins and origin and origin.rstrip("/") not in origins:
            raise AppError("Origen no permitido.", code="FORBIDDEN_ORIGIN")

    @app.before_request
    def _limit_body_size() -> None:
        # Solo la subida de imágenes necesita 6 MB; lo demás es JSON pequeño.
        if request.endpoint in _UPLOAD_ENDPOINTS:
            return
        length = request.content_length
        if length is not None and length > current_app.config["MAX_JSON_LENGTH"]:
            raise AppError("La petición es demasiado grande.", code="PAYLOAD_TOO_LARGE")

    @app.after_request
    def _security_headers(response: Response) -> Response:
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Request-Id"] = getattr(g, "request_id", "")
        if not app.debug and not app.testing:
            response.headers["Strict-Transport-Security"] = "max-age=31536000; includeSubDomains"
        if request.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        response.headers["Content-Security-Policy"] = _content_security_policy(
            app, service_worker=request.path == "/sw.js"
        )
        return response

    @app.after_request
    def _log_request(response: Response) -> Response:
        # Se registra la plantilla de la ruta, no la URL: así no quedan tokens
        # de la tienda, folios ni teléfonos en los logs.
        rule = request.url_rule.rule if request.url_rule else "(sin ruta)"
        elapsed = int((time.monotonic() - getattr(g, "started_at", time.monotonic())) * 1000)
        request_log.info(
            "request_id=%s %s %s %s %sms",
            getattr(g, "request_id", ""),
            request.method,
            rule,
            response.status_code,
            elapsed,
        )
        return response


def _content_security_policy(app: Flask, *, service_worker: bool = False) -> str:
    """CSP para la SPA: fuentes de Google y las imágenes externas que usa el front.

    El service worker de la PWA (`/sw.js`) trae su propia CSP y sus `fetch` se rigen por
    `connect-src`, no por `img-src`: sin los dominios de abajo el worker no podría pedir las
    fotos de R2, el logo ni las fuentes y la tienda los mostraría rotos. Se amplía solo en la
    respuesta del worker; las páginas conservan `connect-src 'self'`.
    """
    images = ["'self'", "data:", "blob:", "https://lh3.googleusercontent.com"]
    r2_public_url = (app.config.get("R2_PUBLIC_URL") or "").rstrip("/")
    if r2_public_url:
        images.append(r2_public_url)
    # Las capas de personalización viven en un bucket r2.dev (seed.sql).
    images.append("https://*.r2.dev")
    connect = ["'self'"]
    if service_worker:
        connect += [h for h in images if h.startswith("https://")]
        connect += ["https://fonts.googleapis.com", "https://fonts.gstatic.com"]
    directives = [
        "default-src 'self'",
        "script-src 'self'",
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
        "font-src 'self' https://fonts.gstatic.com",
        "img-src " + " ".join(images),
        "connect-src " + " ".join(connect),
        "object-src 'none'",
        "base-uri 'self'",
        "form-action 'self'",
        "frame-ancestors 'none'",
    ]
    return "; ".join(directives)
