"""Paso 2.1: login/logout/me (D2)."""

from __future__ import annotations

import pytest
from werkzeug.security import generate_password_hash

from app.models.user import User

_PASSWORD = "clave-segura-123"


@pytest.fixture()
def test_user(db_session):
    user = User(username="miguel_test", password_hash=generate_password_hash(_PASSWORD), is_active=True)
    db_session.add(user)
    db_session.flush()
    yield user
    User.query.filter_by(id=user.id).delete()
    db_session.commit()


def test_login_ok_cookie_httponly(client, test_user):
    resp = client.post("/api/auth/login", json={"username": "miguel_test", "password": _PASSWORD})
    assert resp.status_code == 200
    assert resp.get_json()["user"]["username"] == "miguel_test"

    set_cookie = resp.headers.get("Set-Cookie", "")
    assert "HttpOnly" in set_cookie
    assert "SameSite=Lax" in set_cookie


def test_login_mal_401_generico(client, test_user):
    bad_password = client.post("/api/auth/login", json={"username": "miguel_test", "password": "mal"})
    assert bad_password.status_code == 401
    assert bad_password.get_json()["code"] == "INVALID_CREDENTIALS"

    no_existe = client.post("/api/auth/login", json={"username": "no-existe-xyz", "password": "lo-que-sea"})
    assert no_existe.status_code == 401
    assert no_existe.get_json()["code"] == "INVALID_CREDENTIALS"

    # Mismo mensaje genérico en ambos casos: no se distingue usuario inexistente de contraseña mala.
    assert bad_password.get_json()["error"] == no_existe.get_json()["error"]


def test_login_rate_limit_429(client):
    # IP distinta (vía X-Forwarded-For + ProxyFix) para no compartir el
    # contador con otras pruebas que también llaman a /api/auth/login.
    headers = {"X-Forwarded-For": "203.0.113.5"}
    body = {"username": "no-existe-rate-limit", "password": "lo-que-sea"}

    responses = [client.post("/api/auth/login", json=body, headers=headers) for _ in range(6)]

    assert all(r.status_code == 401 for r in responses[:5])
    assert responses[5].status_code == 429
    assert responses[5].get_json()["code"] == "RATE_LIMITED"


def test_endpoint_protegido_401(client):
    resp = client.get("/api/auth/me")
    assert resp.status_code == 401
    assert resp.get_json()["code"] == "UNAUTHENTICATED"


def test_origin_ajeno_403(client):
    resp = client.post(
        "/api/auth/login",
        json={"username": "miguel_test", "password": _PASSWORD},
        headers={"Origin": "https://sitio-ajeno.example"},
    )
    assert resp.status_code == 403
    assert resp.get_json()["code"] == "FORBIDDEN_ORIGIN"


def test_logout_y_me(client, test_user):
    login_resp = client.post("/api/auth/login", json={"username": "miguel_test", "password": _PASSWORD})
    assert login_resp.status_code == 200

    me_resp = client.get("/api/auth/me")
    assert me_resp.status_code == 200
    assert me_resp.get_json()["user"]["username"] == "miguel_test"

    logout_resp = client.post("/api/auth/logout")
    assert logout_resp.status_code == 204

    me_after = client.get("/api/auth/me")
    assert me_after.status_code == 401
