"""Login, logout, me (D2), límite de intentos, Origin y usuario inicial."""

from __future__ import annotations

from sqlalchemy import select

from app.bootstrap import bootstrap_admin_user
from app.extensions import db
from app.models import Usuario

from conftest import ADMIN_PASSWORD

LOGIN = "/api/auth/login"
GOOD = {"username": "miguel", "password": ADMIN_PASSWORD}


def test_login_ok_cookie_httponly(client, make_user):
    make_user()
    response = client.post(LOGIN, json=GOOD)
    assert response.status_code == 200
    assert response.get_json()["user"]["username"] == "miguel"
    cookie = response.headers["Set-Cookie"]
    assert "HttpOnly" in cookie and "SameSite=Lax" in cookie and "Expires=" in cookie


def test_password_se_guarda_con_hash(app, make_user):
    make_user()
    with app.app_context():
        stored = db.session.scalar(select(Usuario.passwordhash))
    assert ADMIN_PASSWORD not in stored and stored.startswith("scrypt:")


def test_login_mal_401_generico(client, make_user):
    make_user()
    bad = client.post(LOGIN, json={"username": "miguel", "password": "mal"})
    missing = client.post(LOGIN, json={"username": "no-existe", "password": "mal"})
    assert bad.status_code == missing.status_code == 401
    assert bad.get_json()["code"] == missing.get_json()["code"] == "INVALID_CREDENTIALS"
    assert bad.get_json()["error"] == missing.get_json()["error"]


def test_usuario_inactivo_no_entra(client, make_user):
    make_user(activo=False)
    assert client.post(LOGIN, json=GOOD).status_code == 401


def test_desactivar_usuario_cierra_su_sesion(app, admin):
    with app.app_context():
        db.session.scalar(select(Usuario)).activo = False
        db.session.commit()
    assert admin.get("/api/auth/me").status_code == 401


def test_login_rate_limit_429(client):
    body = {"username": "no-existe", "password": "x"}
    responses = [client.post(LOGIN, json=body) for _ in range(6)]
    assert [r.status_code for r in responses[:5]] == [401] * 5
    assert responses[5].status_code == 429
    assert responses[5].get_json()["code"] == "RATE_LIMITED"


def test_cuenta_se_bloquea_tras_varios_fallos(app, client, make_user):
    make_user()
    app.config["LOGIN_MAX_FAILURES"] = 3
    for _ in range(3):
        assert client.post(LOGIN, json={"username": "miguel", "password": "mal"}).status_code == 401
    # Aun con la contraseña correcta, bloqueada: mismo mensaje genérico.
    blocked = client.post(LOGIN, json=GOOD)
    assert blocked.status_code == 401 and blocked.get_json()["code"] == "INVALID_CREDENTIALS"
    with app.app_context():
        assert db.session.scalar(select(Usuario)).bloqueadohasta is not None


def test_endpoint_protegido_401(client):
    response = client.get("/api/auth/me")
    assert response.status_code == 401 and response.get_json()["code"] == "UNAUTHENTICATED"


def test_endpoints_de_administracion_exigen_sesion(client):
    calls = [
        ("get", "/api/sales"), ("post", "/api/sales"), ("get", "/api/sales/1"),
        ("post", "/api/sales/1/payments"), ("post", "/api/sales/1/cancel"),
        ("patch", "/api/sales/1/status"), ("get", "/api/sales/export.csv"),
        ("post", "/api/payments/1/review"), ("get", "/api/printable-qrs"), ("post", "/api/printable-qrs"),
        ("post", "/api/printable-qrs/1/deactivate"), ("post", "/api/products"), ("put", "/api/products/1"),
        ("post", "/api/uploads/image"), ("get", "/api/customers"), ("get", "/api/customers/balances"),
        ("get", "/api/customers/1"), ("put", "/api/customers/1"), ("get", "/api/alerts"),
        ("post", "/api/alerts/ack"), ("get", "/api/pedidos"), ("patch", "/api/pedidos/DE-1/estado"),
        ("post", "/api/pedidos/DE-1/liquidar"), ("post", "/api/pagos/solicitar-qr"),
        ("post", "/api/catalogos/Extras"), ("put", "/api/catalogos/items/1"),
        ("delete", "/api/catalogos/items/1"),
    ]
    for method, url in calls:
        response = getattr(client, method)(url, json={})
        assert response.status_code == 401, (method, url, response.status_code)


def test_origin_ajeno_403(client):
    response = client.post(LOGIN, json=GOOD, headers={"Origin": "https://sitio-ajeno.example"})
    assert response.status_code == 403 and response.get_json()["code"] == "FORBIDDEN_ORIGIN"
    assert client.post(LOGIN, json=GOOD, headers={"Origin": "null"}).status_code == 403


def test_detras_del_proxy_de_vite(app, make_user):
    """El proxy cambia Host a 127.0.0.1:8080 pero conserva el Origin del navegador."""
    make_user()
    app.config["APP_ORIGIN"] = "http://localhost:5173"
    client = app.test_client()
    headers = {"Origin": "http://localhost:5173", "Host": "127.0.0.1:8080"}
    response = client.post(LOGIN, json=GOOD, headers=headers, base_url="http://127.0.0.1:8080")
    assert response.status_code == 200
    logout = client.post("/api/auth/logout", headers=headers, base_url="http://127.0.0.1:8080")
    assert logout.status_code == 204


def test_varios_origenes_separados_por_coma(app, make_user):
    make_user()
    app.config["APP_ORIGIN"] = "http://localhost:5173, http://127.0.0.1:5173"
    response = app.test_client().post(LOGIN, json=GOOD, headers={"Origin": "http://127.0.0.1:5173"})
    assert response.status_code == 200


def test_logout_y_me(client, make_user):
    make_user()
    client.post(LOGIN, json=GOOD)
    assert client.get("/api/auth/me").get_json()["user"]["username"] == "miguel"
    assert client.post("/api/auth/logout").status_code == 204
    assert client.get("/api/auth/me").status_code == 401


def test_bootstrap_crea_usuario_solo_si_no_hay(app):
    app.config.update(ADMIN_USERNAME="miguel", ADMIN_PASSWORD="una-clave-larga-1")
    bootstrap_admin_user(app)
    app.config.update(ADMIN_USERNAME="otro")
    bootstrap_admin_user(app)
    with app.app_context():
        assert db.session.scalars(select(Usuario.username)).all() == ["miguel"]
    limiter_client = app.test_client()
    response = limiter_client.post(LOGIN, json={"username": "miguel", "password": "una-clave-larga-1"})
    assert response.status_code == 200


def test_bootstrap_rechaza_clave_corta(app):
    app.config.update(ADMIN_USERNAME="miguel", ADMIN_PASSWORD="1234")
    bootstrap_admin_user(app)
    with app.app_context():
        assert db.session.scalar(select(Usuario)) is None


def test_cli_create_user_y_set_password(app):
    runner = app.test_cli_runner()
    created = runner.invoke(args=["create-user", "miguel", "--password", "primera-clave-1"])
    assert created.exit_code == 0, created.output
    changed = runner.invoke(args=["set-password", "miguel", "--password", "segunda-clave-2"])
    assert changed.exit_code == 0, changed.output
    assert "clave" not in created.output + changed.output
    response = app.test_client().post(LOGIN, json={"username": "miguel", "password": "segunda-clave-2"})
    assert response.status_code == 200
