"""Paso 1.2: esqueleto de la app (create_app, errores, cabeceras, health)."""

from __future__ import annotations


def test_health_ok(client, db_session):
    resp = client.get("/api/health")
    assert resp.status_code == 200
    body = resp.get_json()
    assert body["status"] == "ok"
    assert body["db"] == "ok"
    assert "version" in body


def test_error_format_404(client):
    resp = client.get("/api/esto-no-existe")
    assert resp.status_code == 404
    body = resp.get_json()
    assert body["code"] == "NOT_FOUND"
    assert isinstance(body["error"], str) and body["error"]
    assert "request_id" in body
    assert body["details"] == {}


def test_error_format_500_sin_traza(app, client):
    @app.route("/api/_test/boom")
    def _boom():
        raise RuntimeError("explota a propósito")

    resp = client.get("/api/_test/boom")
    assert resp.status_code == 500
    body = resp.get_json()
    assert body["code"] == "INTERNAL_ERROR"
    assert "explota" not in body["error"]
    assert "Traceback" not in body["error"]
    assert "RuntimeError" not in body["error"]


def test_security_headers(client):
    resp = client.get("/api/health")
    assert resp.headers.get("X-Content-Type-Options") == "nosniff"
    assert resp.headers.get("X-Frame-Options") == "DENY"
    assert resp.headers.get("Referrer-Policy") == "no-referrer"
    assert resp.headers.get("X-Request-Id")
    assert "default-src" in resp.headers.get("Content-Security-Policy", "")
