"""App factory, formato de errores, cabeceras, health y SPA."""

from __future__ import annotations

import pytest

from app import create_app
from app.config import normalize_database_url


def test_health_ok(client):
    response = client.get("/api/health")
    assert response.status_code == 200
    body = response.get_json()
    assert body["status"] == "ok" and body["db"] == "ok" and "version" in body


def test_error_format_404(client):
    response = client.get("/api/esto-no-existe")
    assert response.status_code == 404
    body = response.get_json()
    assert body["code"] == "NOT_FOUND"
    assert isinstance(body["error"], str) and body["error"]
    assert "request_id" in body and body["details"] == {}


def test_error_format_500_sin_traza(app):
    @app.route("/api/_test/boom")
    def _boom():
        raise RuntimeError("explota a propósito")

    response = app.test_client().get("/api/_test/boom")
    assert response.status_code == 500
    body = response.get_json()
    assert body["code"] == "INTERNAL_ERROR"
    assert "explota" not in body["error"] and "RuntimeError" not in body["error"]


def test_security_headers(client):
    response = client.get("/api/health")
    assert response.headers["X-Content-Type-Options"] == "nosniff"
    assert response.headers["X-Frame-Options"] == "DENY"
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Cache-Control"] == "no-store"
    csp = response.headers["Content-Security-Policy"]
    assert "default-src 'self'" in csp and "fonts.googleapis.com" in csp and "frame-ancestors 'none'" in csp
    assert "Access-Control-Allow-Origin" not in response.headers  # sin CORS


def test_csp_connect_src_solo_se_amplia_para_el_service_worker(app, tmp_path, monkeypatch):
    """El worker necesita pedir fotos y fuentes de otros dominios; las páginas no."""
    (tmp_path / "index.html").write_text("<html></html>")
    (tmp_path / "sw.js").write_text("// worker")
    monkeypatch.setenv("FRONTEND_DIST_DIR", str(tmp_path))
    client = app.test_client()

    def connect_src(path):
        csp = client.get(path).headers["Content-Security-Policy"]
        return next(d for d in csp.split("; ") if d.startswith("connect-src")).split()[1:]

    assert connect_src("/tienda") == ["'self'"]
    assert connect_src("/api/health") == ["'self'"]
    worker = connect_src("/sw.js")
    assert "'self'" in worker and "https://*.r2.dev" in worker
    assert "https://fonts.googleapis.com" in worker and "https://fonts.gstatic.com" in worker


def test_request_id_ajeno_no_se_refleja(client):
    response = client.get("/api/health", headers={"X-Request-Id": "<script>alert(1)</script>"})
    assert "<" not in response.headers["X-Request-Id"]


def test_cuerpo_json_grande_413(admin):
    response = admin.post("/api/sales", data="x" * (300 * 1024), content_type="application/json")
    assert response.status_code == 413
    assert response.get_json()["code"] == "PAYLOAD_TOO_LARGE"


@pytest.mark.parametrize("body", ["esto no es json", "[1, 2]", '"texto"'])
def test_cuerpo_invalido_400(admin, body):
    response = admin.post("/api/sales", data=body, content_type="application/json")
    assert response.status_code == 400
    assert response.get_json()["code"] == "VALIDATION_ERROR"


@pytest.mark.parametrize(
    "url",
    [
        "/api/sales?limit=abc",
        "/api/sales?from=ayer",
        "/api/sales?status=otro",
        "/api/sales?customer_id=999999999999999999",
        "/api/customers?offset=-1",
    ],
)
def test_parametros_invalidos_400(admin, url):
    response = admin.get(url)
    assert response.status_code == 400, response.get_json()


def test_ids_fuera_de_rango_no_dan_500(admin):
    for url in ("/api/sales/99999999999", "/api/products/99999999999", "/api/customers/99999999999"):
        assert admin.get(url).status_code in (400, 404)


def test_texto_con_byte_nulo_no_da_500(admin):
    response = admin.post("/api/products", json={"name": "Ramo\u0000", "price_net": "10.00", "stock": 1})
    assert response.status_code in (201, 400)


def test_spa_sirve_index_y_equipo(app, tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text("TIENDA")
    (tmp_path / "equipo.html").write_text("EQUIPO")
    monkeypatch.setenv("FRONTEND_DIST_DIR", str(tmp_path))
    client = app.test_client()
    assert client.get("/").data == b"TIENDA"
    assert client.get("/pedidos").data == b"TIENDA"
    assert client.get("/equipo").data == b"EQUIPO"
    assert client.get("/api/nada").get_json()["code"] == "NOT_FOUND"
    assert client.get("/../../etc/passwd").data != b"root"


def test_assets_con_hash_se_cachean_un_ano(app, tmp_path, monkeypatch):
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "index-abc123.js").write_text("console.log(1)")
    for name in ("index.html", "equipo.html", "sw.js", "manifest.webmanifest", "registerSW.js"):
        (tmp_path / name).write_text("x")
    monkeypatch.setenv("FRONTEND_DIST_DIR", str(tmp_path))
    client = app.test_client()
    assert client.get("/assets/index-abc123.js").headers["Cache-Control"] == "public, max-age=31536000, immutable"
    for url in ("/", "/equipo", "/index.html", "/sw.js", "/manifest.webmanifest", "/registerSW.js"):
        assert client.get(url).headers["Cache-Control"] == "no-cache", url
    assert client.get("/api/health").headers["Cache-Control"] == "no-store"


def test_produccion_exige_secretos(monkeypatch):
    from app import config

    monkeypatch.setattr(config.ProductionConfig, "SECRET_KEY", config.DEFAULT_DEV_SECRET)
    with pytest.raises(RuntimeError, match="SECRET_KEY"):
        create_app("production")


def test_flask_env_desconocido_falla():
    with pytest.raises(RuntimeError):
        create_app("prod")


@pytest.mark.parametrize(
    "raw",
    ["postgres://u:p@h/db", "postgresql://u:p@h/db", "postgresql+psycopg://u:p@h/db"],
)
def test_normaliza_database_url(raw):
    assert normalize_database_url(raw) == "postgresql+psycopg://u:p@h/db"
