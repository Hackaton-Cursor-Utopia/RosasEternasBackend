"""Defectos confirmados por la revisión de backend (30 nov 2026). Cada prueba
fallaba antes de su corrección."""

from __future__ import annotations

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import func, select, text, update

from app.config import Config, get_config
from app.extensions import db, limiter
from app.integrations import pey_client
from app.integrations.pey_client import PaymentNotice, PeyError
from app.models import (
    CatalogoDescriptivo,
    CatalogoMaestro,
    DetallePedido,
    Pago,
    Pedido,
    Producto,
    Sujeto,
    WebhookEvento,
)
from app.services.customers import get_or_create_by_phone
from app.services.payments import apply_payment_received
from app.timeutil import utcnow

from conftest import ADMIN_PASSWORD, deposit_body, next_slot, qr_event, signed_headers

OWNER = {"name": "Dueña Secreta Ramírez", "phone": "5598765432", "email": "secreto@example.com"}


def _count(app, model, *where) -> int:
    with app.app_context():
        return db.session.scalar(select(func.count()).select_from(model).where(*where))


def _owner(app) -> int:
    with app.app_context():
        customer = get_or_create_by_phone(name=OWNER["name"], phone=OWNER["phone"], email=OWNER["email"])
        db.session.commit()
        return customer.ridsujeto


def _web_order(**changes) -> dict:
    body = {
        "clienteNombre": "Intruso",
        "clienteTelefono": "525598765432",
        "productoNombre": "Ramo Café Toffee",
        "entrega": "recoger",
        "modalidad": "completo",
        "fechaEntrega": next_slot(),
    }
    body.update(changes)
    return body


def _pay(app, payment_id: int, tx: str) -> str:
    """Llega de pey el pago del cobro indicado."""
    with app.app_context():
        payment = db.session.get(Pago, payment_id)
        notice = PaymentNotice(
            transaction_id=tx,
            amount=payment.monto,
            date_paid=datetime.now(timezone.utc),
            num_ref=str(payment.ridpedido),
            metadata={"saleId": str(payment.ridpedido), "paymentId": str(payment_id)},
            codi_qr_id=payment.codiqrid if payment.canalcobro == "QR" else None,
        )
        result = apply_payment_received(notice)
        db.session.commit()
        return result.outcome


def _sale(admin, sale_id) -> dict:
    return admin.get(f"/api/sales/{sale_id}").get_json()


# --- 1) Fuga de datos sin sesión -----------------------------------------------
def test_pedido_anonimo_no_devuelve_datos_del_dueno_del_telefono(app, client, make_product):
    make_product()
    _owner(app)
    response = client.post("/api/pedidos", json=_web_order())
    assert response.status_code == 201, response.get_json()
    raw = response.get_data(as_text=True)
    assert "Dueña" not in json.loads(raw)["clienteNombre"] and "secreto@example.com" not in raw
    assert "Ramírez" not in json.dumps(json.loads(raw), ensure_ascii=False)
    body = response.get_json()
    assert body["clienteNombre"] == "Intruso" and body["clienteCorreo"] is None
    assert body["clienteTelefono"] == "525598765432" and body["notaInterna"] == ""


@pytest.mark.parametrize("phone", ["5598765432", "5500001111"], ids=["cliente-existente", "nuevo"])
def test_estado_de_la_tienda_no_revela_el_nombre(app, client, make_product, fake_pey, phone):
    _owner(app)
    created = client.post(
        "/api/shop/orders",
        json={
            "items": [{"product_id": make_product()}],
            "customer": {"name": "Intruso", "phone": phone},
            "acepta_privacidad": True,
            "delivery": {"type": "pickup", "scheduled_at": next_slot()},
        },
    )
    assert created.status_code == 201
    for response in (created, client.get(f"/api/shop/orders/{created.get_json()['order_token']}")):
        text_body = json.dumps(response.get_json(), ensure_ascii=False)
        assert "Dueña" not in text_body and "secreto" not in text_body
        assert "customer_first_name" not in response.get_json()


def test_anonimo_no_elige_folio_ni_nota_interna(client, admin, make_product):
    make_product(stock=20)
    body = client.post(
        "/api/pedidos", json=_web_order(folio="DE-ELEGIDO-1", notaInterna="YA PAGADO, entregar")
    ).get_json()
    assert body["folio"] != "DE-ELEGIDO-1" and body["notaInterna"] == ""
    # Sin pagar no aparece en el libro; el detalle sí se puede consultar.
    assert admin.get("/api/pedidos").get_json() == []
    saved = admin.get(f"/api/sales/{body['id']}").get_json()
    assert "YA PAGADO" not in (saved["notes"] or "")
    # Con sesión se siguen respetando.
    own = admin.post(
        "/api/pedidos", json=_web_order(folio="DE-ELEGIDO-2", notaInterna="nota de Miguel")
    ).get_json()
    assert own["folio"] == "DE-ELEGIDO-2" and own["notaInterna"] == "nota de Miguel"


def test_pedido_anonimo_sin_pagar_no_altera_al_cliente(app, client, admin, make_product):
    make_product()
    customer_id = _owner(app)
    created = client.post(
        "/api/pedidos", json=_web_order(clienteCorreo="intruso@example.com", aceptaWhatsApp=True)
    ).get_json()
    detail = admin.get(f"/api/customers/{customer_id}").get_json()
    assert detail["customer"]["name"] == OWNER["name"] and detail["customer"]["email"] == OWNER["email"]
    assert detail["customer"]["accepts_whatsapp"] is False
    assert detail["sales"] == [] and detail["totals"]["balance"] == "0.00"
    # Sin pagar tampoco está en el historial, pero el detalle guarda el nombre que se capturó.
    assert admin.get("/api/sales?channel=shop").get_json()["items"] == []
    assert "Intruso" in admin.get(f"/api/sales/{created['id']}").get_json()["notes"]


def test_el_punto_de_venta_corrige_datos_puestos_por_la_web(app, client, admin, make_product, fake_pey):
    product_id = make_product(stock=20)
    client.post("/api/pedidos", json=_web_order(clienteCorreo="falso@example.com"))
    admin.post(
        "/api/sales",
        json={
            "items": [{"product_id": product_id}],
            "customer": {"name": "Real", "phone": "5598765432", "email": "real@example.com"},
        },
    )
    with app.app_context():
        saved = db.session.scalar(select(Sujeto).where(Sujeto.telefono == "5598765432"))
        assert (saved.nombrecompleto, saved.email) == ("Real", "real@example.com")


# --- 2a) Doble cobro: reutilizar y revisar ---------------------------------------
@pytest.mark.parametrize("method", ["push", "qr"])
def test_cobro_pendiente_igual_se_reutiliza(admin, new_sale, fake_pey, method):
    sale_id = new_sale(method="none", **deposit_body())["sale"]["id"]
    url = f"/api/sales/{sale_id}/payments"
    body = {"method": method, "amount": "100.00"}
    first = admin.post(url, json=body)
    again = admin.post(url, json=body)
    assert (first.status_code, again.status_code) == (201, 200), again.get_json()
    assert again.get_json()["payment"]["id"] == first.get_json()["payment"]["id"]
    assert len(fake_pey.push_calls) + len(fake_pey.qr_calls) == 1
    forced = admin.post(url, json={**body, "force_new": True})
    assert forced.status_code == 201
    assert forced.get_json()["payment"]["id"] != first.get_json()["payment"]["id"]


def test_dos_clics_simultaneos_al_cobrar_con_sesion(app, admin, new_sale, fake_pey):
    sale_id = new_sale(method="none", **deposit_body())["sale"]["id"]

    def click(_):
        http = app.test_client()
        limiter.enabled = False
        http.post("/api/auth/login", json={"username": "miguel", "password": ADMIN_PASSWORD})
        return http.post(f"/api/sales/{sale_id}/payments", json={"method": "push"}).status_code

    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = sorted(pool.map(click, range(4)))
    finally:
        limiter.enabled = True
    assert statuses == [200, 200, 200, 201] and len(fake_pey.push_calls) == 1


@pytest.mark.parametrize("order", ["viejo-primero", "nuevo-primero"])
def test_pagar_el_reemplazado_y_el_sustituto_queda_en_revision(app, admin, new_sale, order):
    # Anticipo de $210 sobre $700: ambos pagos "caben" en el saldo.
    data = new_sale(qty=2, **deposit_body())
    sale_id, old = data["sale"]["id"], data["payment"]["id"]
    new = admin.post(
        f"/api/sales/{sale_id}/payments", json={"method": "push", "amount": "210.00"}
    ).get_json()["payment"]["id"]
    first, second = (old, new) if order == "viejo-primero" else (new, old)
    assert _pay(app, first, "tx-1") == "applied"
    assert _pay(app, second, "tx-2") == "review"
    sale = _sale(admin, sale_id)
    assert sale["amount_paid"] == "210.00" and sale["payment_status"] == "revisar"
    flagged = {p["id"]: p for p in sale["payments"]}[second]
    assert flagged["review_reason"] == "exceeds_balance" and flagged["counted"] is False


def test_sustituto_en_cadena_tambien_va_a_revision(app, admin, new_sale):
    data = new_sale(qty=2, **deposit_body())
    sale_id, first = data["sale"]["id"], data["payment"]["id"]
    url = f"/api/sales/{sale_id}/payments"
    admin.post(url, json={"method": "push", "amount": "100.00"})
    third = admin.post(url, json={"method": "qr", "amount": "120.00"}).get_json()["payment"]["id"]
    assert _pay(app, third, "tx-3") == "applied"
    assert _pay(app, first, "tx-1") == "review"


def test_efectivo_y_luego_el_qr_pendiente_va_a_revision(app, admin, new_sale):
    data = new_sale(qty=2, **deposit_body())
    sale_id = data["sale"]["id"]
    admin.post(f"/api/sales/{sale_id}/payments", json={"method": "manual", "amount": "210.00"})
    assert _pay(app, data["payment"]["id"], "tx-late") == "review"
    assert _sale(admin, sale_id)["amount_paid"] == "210.00"


def test_cobro_nuevo_despues_de_pagar_no_es_sustituto(app, admin, new_sale):
    data = new_sale(qty=2, **deposit_body())
    sale_id = data["sale"]["id"]
    assert _pay(app, data["payment"]["id"], "tx-a") == "applied"
    balance = admin.post(f"/api/sales/{sale_id}/payments", json={}).get_json()["payment"]["id"]
    assert _pay(app, balance, "tx-b") == "applied"
    assert _sale(admin, sale_id)["payment_status"] == "paid"


# --- 2b) Respuesta perdida de la notificación ------------------------------------
@pytest.fixture()
def lost_push(monkeypatch, fake_pey):
    """pey recibe la notificación pero la respuesta no llega."""
    sent: list[str] = []

    def create_push(amount, concept, phone, **kwargs):
        sent.append(phone)
        raise PeyError("pey no respondió a tiempo.", retriable=True)

    monkeypatch.setattr(pey_client, "create_push", create_push)
    return sent


def test_push_sin_respuesta_queda_registrada_y_frena_el_reintento(app, admin, new_sale, lost_push):
    sale_id = new_sale(method="none", **deposit_body())["sale"]["id"]
    url = f"/api/sales/{sale_id}/payments"
    first = admin.post(url, json={"method": "push"})
    assert first.status_code == 503 and first.get_json()["details"]["push_may_have_been_sent"] is True
    assert _count(app, WebhookEvento, WebhookEvento.tipoevento == "intento.push") == 1
    retry = admin.post(url, json={"method": "push"})
    assert retry.status_code == 429 and len(lost_push) == 1


def test_el_limite_cuenta_los_intentos_fallidos(app, admin, new_sale, lost_push):
    sale_id = new_sale(method="none", **deposit_body())["sale"]["id"]
    url = f"/api/sales/{sale_id}/payments"
    for _ in range(5):
        admin.post(url, json={"method": "push"})
        with app.app_context():  # pasa el minuto de espera, no la ventana de 10
            db.session.execute(
                update(WebhookEvento).values(recibidoen=utcnow() - timedelta(minutes=2))
            )
            db.session.commit()
    assert len(lost_push) == 3


def test_el_intento_no_guarda_el_telefono(app, admin, new_sale, lost_push):
    sale_id = new_sale(method="none", **deposit_body())["sale"]["id"]
    admin.post(f"/api/sales/{sale_id}/payments", json={"method": "push"})
    with app.app_context():
        payload = db.session.scalar(select(WebhookEvento.payload))
    assert payload is not None and "5512345678" not in json.dumps(payload)


# --- 2c) Doble envío de la venta con push ----------------------------------------
def _push_sale(product_id: int, qty: int = 1) -> dict:
    return {
        "items": [{"product_id": product_id, "qty": qty}],
        "customer": {"name": "Laura", "phone": "5512345678"},
        "charge": {"method": "push"},
    }


def test_doble_envio_de_venta_con_push(app, admin, make_product, fake_pey):
    body = _push_sale(make_product(stock=20))
    first = admin.post("/api/sales", json=body)
    again = admin.post("/api/sales", json=body)
    assert (first.status_code, again.status_code) == (201, 200), again.get_json()
    assert again.get_json()["sale"]["id"] == first.get_json()["sale"]["id"]
    assert again.get_json()["payment"]["id"] == first.get_json()["payment"]["id"]
    assert again.get_json()["order_token"] is None
    assert _count(app, Pedido) == 1 and len(fake_pey.push_calls) == 1
    # Una venta distinta al mismo teléfono sí procede.
    other = admin.post("/api/sales", json=_push_sale(body["items"][0]["product_id"], qty=2))
    assert other.status_code == 201 and len(fake_pey.push_calls) == 2


@pytest.mark.parametrize("phone", ["5512345678", "5587654321"])
def test_doble_envio_simultaneo(app, admin, make_product, fake_pey, monkeypatch, phone):
    real = pey_client.create_push

    def slow(*args, **kwargs):
        time.sleep(0.2)
        return real(*args, **kwargs)

    monkeypatch.setattr(pey_client, "create_push", slow)
    body = _push_sale(make_product(stock=20))
    body["customer"]["phone"] = phone

    def click(_):
        http = app.test_client()
        http.post("/api/auth/login", json={"username": "miguel", "password": ADMIN_PASSWORD})
        return http.post("/api/sales", json=body).status_code

    limiter.enabled = False
    try:
        with ThreadPoolExecutor(max_workers=4) as pool:
            statuses = sorted(pool.map(click, range(4)))
    finally:
        limiter.enabled = True
    assert statuses == [200, 200, 200, 201], statuses
    assert _count(app, Pedido) == 1 and len(fake_pey.push_calls) == 1


def test_doble_envio_en_la_tienda(app, client, make_product, fake_pey):
    body = {
        "items": [{"product_id": make_product(stock=20)}],
        "customer": {"name": "Ana", "phone": "5598765432"},
        "pay_method": "push",
        "acepta_privacidad": True,
        "delivery": {"type": "pickup", "scheduled_at": next_slot()},
    }
    assert client.post("/api/shop/orders", json=body).status_code == 201
    again = client.post("/api/shop/orders", json=body)
    assert again.status_code == 429 and set(again.get_json()["details"]) <= {"retry_after_seconds"}
    assert _count(app, Pedido) == 1 and len(fake_pey.push_calls) == 1


# --- 3) APROBADO solo con el saldo pagado -----------------------------------------
def test_estado_por_folio_no_aprueba_con_saldo_pendiente(app, admin, client, new_sale):
    data = new_sale(qty=2, **deposit_body())
    sale_id, folio = data["sale"]["id"], data["sale"]["folio"]
    url = f"/api/pagos/estado/{folio}"
    _pay(app, data["payment"]["id"], "tx-dep")
    partial = client.get(url).get_json()
    assert partial["estatus"] == "PENDIENTE" and partial["anticipoPagado"] is True
    assert partial["saldo"] == 490 and partial["fechaPago"] is None
    # El cobro del saldo vence sin pagarse: sigue sin aprobarse.
    balance = admin.post(f"/api/sales/{sale_id}/payments", json={}).get_json()["payment"]["id"]
    with app.app_context():
        db.session.get(Pago, balance).estado = "Vencido"
        db.session.commit()
    assert client.get(url).get_json()["estatus"] == "PENDIENTE"
    last = admin.post(f"/api/sales/{sale_id}/payments", json={}).get_json()["payment"]["id"]
    _pay(app, last, "tx-bal")
    done = client.get(url).get_json()
    assert done["estatus"] == "APROBADO" and done["saldo"] == 0 and done["fechaPago"]


# --- 4) Límite de notificaciones con concurrencia -----------------------------------
def _concurrent_push_statuses(app, folios, *, logged_in: bool):
    def ask(folio):
        http = app.test_client()
        if logged_in:
            assert http.post("/api/auth/login", json={"username": "miguel", "password": ADMIN_PASSWORD}).status_code == 200
        return http.post(
            "/api/pagos/solicitar-codi", json={"folio": folio, "telefono": "5512345678"}
        ).status_code

    limiter.enabled = False
    try:
        with ThreadPoolExecutor(max_workers=8) as pool:
            return sorted(pool.map(ask, folios))
    finally:
        limiter.enabled = True


def _eight_unpaid_sales(admin, make_product, monkeypatch):
    product_id = make_product(stock=50)
    folios = []
    for _ in range(8):
        body = _push_sale(product_id)
        body["charge"] = {"method": "none"}
        folios.append(admin.post("/api/sales", json=body).get_json()["sale"]["folio"])
    real = pey_client.create_push

    def slow(*args, **kwargs):
        time.sleep(0.3)
        return real(*args, **kwargs)

    monkeypatch.setattr(pey_client, "create_push", slow)
    return folios


def test_limite_por_telefono_aguanta_concurrencia(app, admin, make_product, fake_pey, monkeypatch):
    """Panel (con sesión): 3 notificaciones cada 10 minutos."""
    folios = _eight_unpaid_sales(admin, make_product, monkeypatch)
    statuses = _concurrent_push_statuses(app, folios, logged_in=True)
    assert statuses == [200] * 3 + [429] * 5, statuses
    assert len(fake_pey.push_calls) == 3


def test_limite_publico_por_telefono_aguanta_concurrencia(app, admin, make_product, fake_pey, monkeypatch):
    """Sin sesión: 1 notificación cada 30 minutos por teléfono, aun con 8 peticiones a la vez."""
    folios = _eight_unpaid_sales(admin, make_product, monkeypatch)
    statuses = _concurrent_push_statuses(app, folios, logged_in=False)
    assert statuses == [200] + [429] * 7, statuses
    assert len(fake_pey.push_calls) == 1


# --- 5) pey-smoke no toca ninguna venta -------------------------------------------
def test_pey_smoke_usa_numref_cero(app, new_sale, fake_pey, send_webhook):
    data = new_sale()  # venta #1
    assert data["sale"]["id"] == 1
    app.config["PEY_MAX_AMOUNT"] = "0.01"
    result = app.test_cli_runner().invoke(args=["pey-smoke", "--confirmar"])
    assert result.exit_code == 0, result.output
    smoke = fake_pey.qr_calls[-1]
    assert str(smoke["num_ref"]) == "0" and smoke["amount"] == Decimal("0.01")
    assert "numRef 0" in result.output
    event = qr_event(amount="0.01", tx="01SMOKE", qr_id=smoke["id"])
    event["numRef"] = "0"
    assert send_webhook(event).get_json()["result"] == "unmatched"


# --- 6) Entradas absurdas no dan 500 ------------------------------------------------
HUGE = "1e999999999"


@pytest.mark.parametrize(
    "method,url,body",
    [
        ("post", "/api/products", {"name": "x", "price_net": HUGE}),
        ("post", "/api/products", {"name": "x", "precioUnitario": HUGE}),
        ("post", "/api/products", {"name": "x", "price_net": "1.00", "tax_rate": HUGE}),
        ("post", "/api/sales", {"items": [{"express": {"name": "x", "unit_price": HUGE}}]}),
        ("post", "/api/sales", {"items": [{"product_id": 1}], "expected_total": HUGE}),
        ("post", "/api/sales", {"items": [{"product_id": 1}], "payment_plan": "deposit",
                                "deposit_amount": HUGE, "customer": {"name": "a", "phone": "5512345678"}}),
        ("post", "/api/sales/1/payments", {"amount": HUGE}),
        ("post", "/api/catalogos/Extras", {"nombre": "x", "precioextra": HUGE}),
        ("post", "/api/products", {"name": "x\ud800", "price_net": "1.00"}),
    ],
)
def test_numeros_y_textos_absurdos_400(admin, make_product, fake_pey, method, url, body):
    product_id = make_product()
    admin.post("/api/sales", json={"items": [{"product_id": product_id}], "charge": {"method": "none"}})
    response = getattr(admin, method)(url, data=json.dumps(body), content_type="application/json")
    assert response.status_code in (400, 404), (response.status_code, response.get_json())


@pytest.mark.parametrize(
    "url", ["/api/shop/orders", "/api/pedidos", "/api/auth/login", "/api/shop/quote"]
)
@pytest.mark.parametrize("opening,closing", [("[", "]"), ('{"a":', "}")], ids=["lista", "objeto"])
def test_json_muy_anidado_400(client, url, opening, closing):
    body = opening * 40_000 + "1" + closing * 40_000
    response = client.post(url, data=body, content_type="application/json")
    assert response.status_code == 400, response.status_code


def test_json_muy_anidado_al_liquidar(admin, make_product):
    make_product()
    admin.post("/api/pedidos", json=_web_order(folio="DE-ANIDADO", clienteNombre="Cliente Mostrador"))
    body = "[" * 40_000 + "]" * 40_000
    response = admin.post("/api/pedidos/DE-ANIDADO/liquidar", data=body, content_type="application/json")
    assert response.status_code == 400


# --- Menores ---------------------------------------------------------------------
@pytest.mark.parametrize(
    "change",
    [
        {"transactionId": "01\u0000X"},
        {"codiQrId": "ab\u0000c"},
        {"numRef": "1\u0000"},
        {"transactionId": "01\ud800"},
        {"metadata": {"trackingKey": "a\u0000b", "externalMetadata": {"folio": "x\u0000"}}},
    ],
)
def test_webhook_con_caracteres_invalidos_no_da_500(client, change):
    event = {**qr_event(amount="0.01", tx="01OK", qr_id="abc"), **change}
    body = json.dumps(event)
    response = client.post("/api/webhooks/pey", data=body, headers=signed_headers(body))
    assert response.status_code == 200, response.get_json()


@pytest.mark.parametrize(
    "unreadable",
    [
        {"id": "01BAD", "status": "PAID", "amount": "no-numero"},
        {"status": "PAID", "amount": 700},
        {"id": "01NEW", "status": "PAID", "amount": 700, "payableType": "ALGO_NUEVO"},
    ],
)
@pytest.mark.parametrize("method", ["qr", "push"])
def test_no_se_vence_un_cobro_con_un_pago_ilegible(app, new_sale, fake_pey, unreadable, method):
    from app.services.reconcile import reconcile

    data = new_sale(method=method, **deposit_body())
    if method == "qr":
        fake_pey.by_qr[data["payment"]["codi_qr_id"]] = [unreadable]
    else:
        fake_pey.by_id[fake_pey.push_calls[0]["id"]] = unreadable
    with app.app_context():
        db.session.execute(update(Pago).values(venceen=utcnow() - timedelta(minutes=5)))
        db.session.commit()
        summary = reconcile()
        assert db.session.get(Pago, data["payment"]["id"]).estado == "Pendiente"
    assert summary["expired"] == 0 and summary["errors"] >= 1


def test_los_errores_de_sql_no_muestran_parametros(app):
    assert Config.SQLALCHEMY_ENGINE_OPTIONS.get("hide_parameters") is True
    with app.app_context():
        with pytest.raises(Exception) as error:
            db.session.execute(text("SELECT :secreto FROM tabla_que_no_existe"), {"secreto": "5512345678"})
        db.session.rollback()
    assert "5512345678" not in str(error.value)


def test_un_tercero_no_deja_fuera_a_miguel(app, make_user):
    make_user()
    app.config["LOGIN_MAX_FAILURES"] = 3
    miguel = app.test_client()
    good = {"username": "miguel", "password": ADMIN_PASSWORD}
    assert miguel.post("/api/auth/login", json=good).status_code == 200
    miguel.post("/api/auth/logout")
    attacker, headers = app.test_client(), {"X-Forwarded-For": "203.0.113.9"}
    for _ in range(4):
        attacker.post("/api/auth/login", json={"username": "miguel", "password": "mal"}, headers=headers)
    # Desde otro equipo sigue bloqueada; desde uno donde ya entró, no.
    stranger = app.test_client().post(
        "/api/auth/login", json=good, headers={"X-Forwarded-For": "203.0.113.10"}
    )
    assert stranger.status_code == 401
    assert miguel.post("/api/auth/login", json=good).status_code == 200


def test_el_equipo_conocido_no_vale_tras_cambiar_la_contrasena(app, make_user):
    make_user()
    app.config["LOGIN_MAX_FAILURES"] = 2
    miguel = app.test_client()
    miguel.post("/api/auth/login", json={"username": "miguel", "password": ADMIN_PASSWORD})
    app.test_cli_runner().invoke(args=["set-password", "miguel", "--password", "otra-clave-larga-2"])
    attacker = app.test_client()
    for _ in range(2):
        attacker.post("/api/auth/login", json={"username": "miguel", "password": "mal"},
                      headers={"X-Forwarded-For": "203.0.113.11"})
    response = miguel.post("/api/auth/login", json={"username": "miguel", "password": "otra-clave-larga-2"})
    assert response.status_code == 401


def test_sin_flask_env_se_asume_produccion(monkeypatch):
    monkeypatch.delenv("FLASK_ENV", raising=False)
    config = get_config()
    assert config.__name__ == "ProductionConfig" and config.SESSION_COOKIE_SECURE is True
    assert not getattr(config, "DEBUG", False)


def test_candado_de_stock_for_update(app, new_sale):
    """Mientras otra transacción tiene el producto, el pago espera y lee el stock
    ya actualizado: nunca aparta una unidad que ya no existe."""
    data = new_sale(qty=1, stock=1)
    outcome: list[str] = []
    with app.app_context():
        other = db.engine.connect()
    transaction = other.begin()
    other.execute(
        select(Producto.stock).where(Producto.ridproducto == data["product_id"]).with_for_update()
    )
    other.execute(
        update(Producto).where(Producto.ridproducto == data["product_id"]).values(stock=0)
    )
    thread = threading.Thread(target=lambda: outcome.append(_pay(app, data["payment"]["id"], "tx-s")))
    thread.start()
    thread.join(timeout=0.8)
    assert thread.is_alive(), "el pago no esperó el candado"
    transaction.commit()
    other.close()
    thread.join(timeout=10)
    assert outcome == ["review"]
    with app.app_context():
        assert db.session.get(Producto, data["product_id"]).stock == 0
        assert db.session.scalar(select(DetallePedido.cantidadapartada)) == 0
        assert db.session.get(Pago, data["payment"]["id"]).motivorevision == "SinStock"


# --- Segunda revisión: doble envío ------------------------------------------------
def _line(product_id: int, **extra) -> dict:
    return {"product_id": product_id, "qty": 1, **extra}


@pytest.mark.parametrize(
    "first,second",
    [
        ({"description": "Rosas rojas"}, {"description": "Rosas azules"}),
        ({"dedication": {"message": "Para Ana"}}, {"dedication": {"message": "Para Eva"}}),
        ({"extras": [{"key": "perlas"}]}, {"extras": [{"key": "otro"}]}),
        ({}, {"made_to_order": True}),
    ],
    ids=["descripcion", "dedicatoria", "extra-mismo-precio", "encargo"],
)
def test_ventas_con_renglones_distintos_no_son_doble_envio(app, admin, make_product, fake_pey, first, second):
    with app.app_context():
        extras = db.session.scalar(select(CatalogoMaestro).where(CatalogoMaestro.nombrecatalogo == "Extras"))
        db.session.add(CatalogoDescriptivo(ridcatalogo=extras.ridcatalogo, clave="otro",
                                           nombreitem="Otro extra", precioextra=Decimal("150.00")))
        db.session.commit()
    product_id = make_product(stock=20)
    body = _push_sale(product_id)
    one = admin.post("/api/sales", json={**body, "items": [_line(product_id, **first)]})
    two = admin.post("/api/sales", json={**body, "items": [_line(product_id, **second)]})
    assert (one.status_code, two.status_code) == (201, 201), two.get_json()
    assert two.get_json()["sale"]["id"] != one.get_json()["sale"]["id"]


@pytest.mark.parametrize(
    "change",
    [
        {"notes": "Entregar por la tarde"},
        {"delivery": {"type": "pickup", "branch_name": "Otra sucursal"}},
        {"contact_origin": "WhatsApp"},
        {"channel": "express"},
    ],
    ids=["notas", "entrega", "origen", "canal"],
)
def test_ventas_con_otros_datos_no_son_doble_envio(admin, make_product, fake_pey, change):
    body = _push_sale(make_product(stock=20))
    assert admin.post("/api/sales", json=body).status_code == 201
    assert admin.post("/api/sales", json={**body, **change}).status_code == 201
    assert len(fake_pey.push_calls) == 2


def test_un_pedido_web_no_es_doble_envio_del_punto_de_venta(app, admin, client, make_product, fake_pey):
    body = _push_sale(make_product(stock=20))
    web = client.post(
        "/api/shop/orders",
        json={
            "items": body["items"],
            "customer": body["customer"],
            "pay_method": "push",
            "acepta_privacidad": True,
            "delivery": {"type": "pickup", "scheduled_at": next_slot()},
        },
    )
    assert web.status_code == 201
    pos = admin.post("/api/sales", json=body)
    assert pos.status_code == 201, pos.get_json()
    assert pos.get_json()["sale"]["channel"] == "pos" and _count(app, Pedido) == 2


# --- Segunda revisión: cobros pendientes que ya no caben ------------------------
def _two_charges(admin, new_sale, first: str, second: str, method: str = "qr"):
    sale_id = new_sale(method="none", **deposit_body())["sale"]["id"]  # total $700
    url = f"/api/sales/{sale_id}/payments"
    a = admin.post(url, json={"method": method, "amount": first}).get_json()["payment"]["id"]
    b = admin.post(url, json={"method": method, "amount": second}).get_json()["payment"]["id"]
    return sale_id, url, a, b


def test_no_se_reutiliza_un_cobro_mayor_al_saldo(app, admin, new_sale):
    sale_id, url, a, b = _two_charges(admin, new_sale, "100.00", "700.00")
    assert _pay(app, a, "tx-a") == "applied"
    again = admin.post(url, json={"method": "qr", "amount": "700.00"})
    assert again.status_code == 409 and again.get_json()["code"] == "AMOUNT_EXCEEDS_BALANCE"
    pending = {p["id"]: p for p in _sale(admin, sale_id)["payments"]}[b]
    assert pending["status"] == "cancelled" and pending["qr_string"] is None


def test_no_se_reutiliza_el_gemelo_de_un_cobro_pagado(app, admin, new_sale):
    data = new_sale(qty=2, **deposit_body())  # QR de $210
    sale_id, first = data["sale"]["id"], data["payment"]["id"]
    url = f"/api/sales/{sale_id}/payments"
    twin = admin.post(url, json={"method": "qr", "amount": "210.00", "force_new": True}).get_json()["payment"]["id"]
    assert _pay(app, first, "tx-1") == "applied"
    assert {p["id"]: p["status"] for p in _sale(admin, sale_id)["payments"]}[twin] == "cancelled"
    again = admin.post(url, json={"method": "qr", "amount": "210.00"})
    assert again.status_code == 201 and again.get_json()["payment"]["id"] not in (first, twin)


def test_venta_liquidada_no_reutiliza_ni_muestra_cobros(app, admin, client, new_sale):
    sale_id, url, a, b = _two_charges(admin, new_sale, "700.00", "100.00")
    assert _pay(app, a, "tx-total") == "applied"
    again = admin.post(url, json={"method": "qr", "amount": "100.00"})
    assert again.status_code == 409 and again.get_json()["code"] == "SALE_NOT_PAYABLE"
    sale = _sale(admin, sale_id)
    assert [p["status"] for p in sale["payments"]] == ["paid", "cancelled"]
    assert all(p["qr_string"] is None for p in sale["payments"])


def test_la_tienda_no_muestra_un_cobro_que_ya_no_cabe(app, admin, client, make_product, fake_pey):
    created = client.post(
        "/api/shop/orders",
        json={
            "items": [{"product_id": make_product()}],
            "customer": {"name": "Ana", "phone": "5598765432"},
            "acepta_privacidad": True,
            "delivery": {"type": "pickup", "scheduled_at": next_slot()},
        },
    ).get_json()  # total $350
    url = f"/api/sales/{created['order_number']}/payments"
    partial = admin.post(url, json={"method": "qr", "amount": "100.00"}).get_json()["payment"]["id"]
    admin.post(url, json={"method": "qr", "amount": "350.00"})
    assert _pay(app, partial, "tx-parcial") == "applied"  # llega tarde el de $100
    status = client.get(f"/api/shop/orders/{created['order_token']}").get_json()
    assert status["balance"] == "250.00" and status["payment"] is None and status["can_retry"] is True


@pytest.mark.parametrize("amount", ["1e999999999", "-1e999999999"])
@pytest.mark.parametrize("field", ["amount", "datePaid", "extra"])
def test_webhook_con_numero_infinito_no_da_500(client, field, amount):
    body = json.dumps({**qr_event(amount="0.01", tx="01INF", qr_id="abc"), field: "__N__"})
    body = body.replace('"__N__"', amount)
    response = client.post("/api/webhooks/pey", data=body, headers=signed_headers(body))
    assert response.status_code == 200, response.get_json()
