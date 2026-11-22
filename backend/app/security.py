"""Cabeceras de seguridad y request_id (login_required llega en el paso 2.1)."""

from __future__ import annotations

import uuid

from flask import Flask, Response, g, request


def register_security(app: Flask) -> None:
    @app.before_request
    def _assign_request_id() -> None:
        g.request_id = request.headers.get("X-Request-Id", uuid.uuid4().hex[:8])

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
