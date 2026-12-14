"""Horarios de entrega (un pedido por bloque), código de entrega y reglas de estado."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import update

from app.extensions import db
from app.models import Pedido
from app.services import delivery
from app.timeutil import LOCAL_TZ, utcnow
from conftest import free_slot, next_slot, qr_event

SLOTS = "/api/shop/slots"
ORDERS = "/api/shop/orders"
CUSTOMER = {"name": "Ana López", "phone": "5598765432"}

# Miércoles 16 dic 2026, 09:00 en CDMX.
NOW = datetime(2026, 12, 16, 9, 0, tzinfo=LOCAL_TZ).astimezone(timezone.utc)


@pytest.fixture()
def frozen(monkeypatch):
    monkeypatch.setattr(delivery, "utcnow", lambda: NOW)


def at(day: int, hour: int, month: int = 12) -> str:
    return datetime(2026, month, day, hour, tzinfo=LOCAL_TZ).isoformat()


def shop_body(product_id, when, **extra) -> dict:
    body = {
        "items": [{"product_id": product_id, "qty": 1}],
        "customer": CUSTOMER,
        "acepta_privacidad": True,
        "delivery": {"type": "pickup", "scheduled_at": when},
    }
    body.update(extra)
    return body


def slot_map(client, **query) -> dict:
    params = "&".join(f"{k}={v}" for k, v in {"days": 14, **query}.items())
    days = client.get(f"{SLOTS}?{params}").get_json()["days"]
    return {s["start"]: s["available"] for d in days for s in d["slots"]}


def pay(client, send_webhook, fake_pey, created, tx="01TXPAGO") -> None:
    from decimal import Decimal

    amount = Decimal(created["payment"]["amount"])
    send_webhook(qr_event(amount=amount, tx=tx, qr_id=fake_pey.qr_calls[-1]["id"]))


def paid_shop_order(client, make_product, send_webhook, fake_pey, when=None, **extra) -> dict:
    response = client.post(ORDERS, json=shop_body(make_product(stock=50), when or at(18, 13), **extra))
    assert response.status_code == 201, response.get_json()
    created = response.get_json()
    pay(client, send_webhook, fake_pey, created, tx=f"01TX{created['order_number']}")
    return created


# --- GET /api/shop/slots ------------------------------------------------------------
def test_forma_del_calendario(client, frozen):
    body = client.get(f"{SLOTS}?days=7").get_json()
    assert body["timezone"] == "America/Mexico_City"
    dates = [d["date"] for d in body["days"]]
    assert dates == ["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-19", "2026-12-21", "2026-12-22"]
    first = body["days"][0]["slots"]
    assert first[0] == {
        "start": "2026-12-16T10:00:00-06:00",
        "end": "2026-12-16T13:00:00-06:00",
        "label": "10:00 – 13:00",
        "available": False,  # empieza en menos de 3 h
    }
    assert [s["available"] for s in first] == [False, True, True]
    assert [s["label"] for s in first] == ["10:00 – 13:00", "13:00 – 16:00", "16:00 – 19:00"]


def test_domingo_cerrado_y_limites_de_days(client, frozen):
    assert "2026-12-20" not in [d["date"] for d in client.get(f"{SLOTS}?days=10").get_json()["days"]]
    assert client.get(f"{SLOTS}?days=0").status_code == 400
    assert client.get(f"{SLOTS}?days=61").status_code == 400
    assert len(client.get(SLOTS).get_json()["days"]) == 18  # 21 días sin 3 domingos


def test_bajo_pedido_pide_dos_dias(client, frozen):
    days = client.get(f"{SLOTS}?days=7&made_to_order=1").get_json()["days"]
    assert days[0]["date"] == "2026-12-18"
    assert all(s["available"] for s in days[0]["slots"])


def test_bloque_ocupado_y_segundo_pedido_409(client, make_product, fake_pey):
    when = free_slot(client)
    first = client.post(ORDERS, json=shop_body(make_product(stock=50), when))
    assert first.status_code == 201, first.get_json()
    assert slot_map(client)[when] is False
    second = client.post(ORDERS, json=shop_body(make_product(stock=50), when, customer={"name": "Luis", "phone": "5511112222"}))
    assert second.status_code == 409
    assert second.get_json()["code"] == "SLOT_TAKEN"
    assert second.get_json()["error"] == "Ese horario ya no está disponible. Elige otro."
    other = client.post(ORDERS, json=shop_body(make_product(stock=50), free_slot(client), customer={"name": "Luis", "phone": "5511112222"}))
    assert other.status_code == 201


def test_pedido_sin_pagar_libera_el_bloque_a_los_30_minutos(app, client, make_product, fake_pey):
    when = free_slot(client)
    created = client.post(ORDERS, json=shop_body(make_product(stock=50), when)).get_json()
    assert slot_map(client)[when] is False
    with app.app_context():
        db.session.execute(
            update(Pedido)
            .where(Pedido.ridpedido == created["order_number"])
            .values(fechapedido=utcnow() - timedelta(minutes=31))
        )
        db.session.commit()
    assert slot_map(client)[when] is True
    again = client.post(ORDERS, json=shop_body(make_product(stock=50), when, customer={"name": "Luis", "phone": "5511112222"}))
    assert again.status_code == 201


def test_pedido_pagado_conserva_el_bloque_y_el_cancelado_lo_libera(
    app, client, admin, make_product, fake_pey, send_webhook, frozen
):
    created = paid_shop_order(client, make_product, send_webhook, fake_pey)
    with app.app_context():
        db.session.execute(
            update(Pedido).where(Pedido.ridpedido == created["order_number"]).values(fechapedido=NOW - timedelta(days=1))
        )
        db.session.commit()
    assert slot_map(client)[at(18, 13)] is False
    assert admin.post(f"/api/sales/{created['order_number']}/cancel", json={"reason": "Ya no lo quiere"}).status_code == 200
    assert slot_map(client)[at(18, 13)] is True


def test_tienda_exige_horario(app, client, make_product, fake_pey, frozen):
    body = shop_body(make_product(), None)
    body["delivery"].pop("scheduled_at")
    for payload in (body, {k: v for k, v in body.items() if k != "delivery"}):
        response = client.post(ORDERS, json=payload)
        assert response.status_code == 400
        assert response.get_json()["error"] == "Elige la fecha y el horario de entrega."


@pytest.mark.parametrize(
    "when",
    [at(18, 11), at(20, 13), at(16, 10), at(10, 13), "2026-12-18T19:00:00-06:00"],
    ids=["no-es-bloque", "domingo", "muy-pronto", "pasado", "fuera-de-horario"],
)
def test_horario_invalido_400(client, make_product, fake_pey, frozen, when):
    response = client.post(ORDERS, json=shop_body(make_product(), when))
    assert response.status_code == 400 and response.get_json()["code"] == "SLOT_INVALID"


def test_bajo_pedido_respeta_dos_dias(client, make_product, fake_pey, frozen):
    custom = {"items": [{"custom": {"roses": 12}}], "delivery": {"type": "pickup", "scheduled_at": at(17, 13)}}
    too_soon = client.post(ORDERS, json=shop_body(make_product(), at(17, 13), **custom))
    assert too_soon.status_code == 400 and too_soon.get_json()["code"] == "SLOT_INVALID"
    custom["delivery"]["scheduled_at"] = at(18, 13)
    assert client.post(ORDERS, json=shop_body(make_product(), at(18, 13), **custom)).status_code == 201


def test_mismo_instante_en_otra_zona_cuenta(client, make_product, fake_pey, frozen):
    when = datetime(2026, 12, 18, 13, tzinfo=LOCAL_TZ).astimezone(timezone.utc).isoformat()
    assert client.post(ORDERS, json=shop_body(make_product(stock=50), when)).status_code == 201


# --- Panel y /api/pedidos ----------------------------------------------------------------
def test_panel_horario_opcional_libre_y_en_el_futuro(admin, make_product, fake_pey, frozen):
    product = make_product(stock=50)

    def sale(when=None):
        body = {"items": [{"product_id": product, "qty": 1}], "charge": {"method": "manual", "manual_method": "cash"}}
        if when:
            body["delivery"] = {"type": "pickup", "scheduled_at": when}
        return admin.post("/api/sales", json=body)

    assert sale().status_code == 201  # sin horario
    assert sale(at(16, 10)).status_code == 201  # sin anticipación mínima: Miguel decide
    taken = sale(at(16, 10))
    assert taken.status_code == 409 and taken.get_json()["code"] == "SLOT_TAKEN"
    assert sale(at(15, 13)).get_json()["code"] == "SLOT_INVALID"  # ya pasó
    assert sale(at(18, 11)).get_json()["code"] == "SLOT_INVALID"  # no es un bloque


def test_pedidos_legacy_fecha_entrega(client, admin, make_product, fake_pey):
    make_product()
    body = {"clienteNombre": "Ana", "clienteTelefono": "525598765432", "productoNombre": "Ramo Café Toffee"}
    missing = client.post("/api/pedidos", json=body)
    assert missing.status_code == 400 and "horario" in missing.get_json()["error"]
    when = next_slot()
    ok = client.post("/api/pedidos", json={**body, "fechaEntrega": when})
    assert ok.status_code == 201, ok.get_json()
    again = client.post("/api/pedidos", json={**body, "fechaEntrega": when, "clienteTelefono": "525511112222"})
    assert again.status_code == 409 and again.get_json()["code"] == "SLOT_TAKEN"
    # El panel la manda opcional, con las reglas del panel.
    express = {**body, "clienteNombre": "Cliente Mostrador", "tipoVenta": "existencia"}
    assert admin.post("/api/pedidos", json=express).status_code == 201
    taken = admin.post("/api/pedidos", json={**express, "fechaEntrega": when})
    assert taken.status_code == 409


# --- Código de entrega ---------------------------------------------------------------------
def test_codigo_solo_despues_de_pagar(client, make_product, fake_pey, send_webhook, frozen):
    created = client.post(ORDERS, json=shop_body(make_product(stock=50), at(18, 13))).get_json()
    url = f"{ORDERS}/{created['order_token']}"
    before = client.get(url).get_json()
    assert before["delivery_code"] is None
    assert before["scheduled_at"] == "2026-12-18T19:00:00Z" and before["delivery_type"] == "pickup"
    pay(client, send_webhook, fake_pey, created)
    code = client.get(url).get_json()["delivery_code"]
    assert len(code) == 4 and code.isdigit()


def test_codigo_determinista_y_sin_fuga_al_panel(app, admin, client, make_product, fake_pey, send_webhook, frozen):
    created = paid_shop_order(client, make_product, send_webhook, fake_pey)
    code = client.get(f"{ORDERS}/{created['order_token']}").get_json()["delivery_code"]
    with app.app_context():
        assert delivery.delivery_code(created["order_number"]) == code
    panel = [
        admin.get(f"/api/sales/{created['order_number']}").get_data(as_text=True),
        admin.get("/api/pedidos").get_data(as_text=True),
        admin.get("/api/sales").get_data(as_text=True),
    ]
    assert all("delivery_code" not in text and "codigoEntrega" not in text for text in panel)


def test_codigo_nulo_si_se_cancela(admin, client, make_product, fake_pey, send_webhook, frozen):
    created = paid_shop_order(client, make_product, send_webhook, fake_pey)
    admin.post(f"/api/sales/{created['order_number']}/cancel", json={"reason": "Ya no lo quiere"})
    assert client.get(f"{ORDERS}/{created['order_token']}").get_json()["delivery_code"] is None


# --- Reglas de estado ----------------------------------------------------------------------
def _code(client, created) -> str:
    return client.get(f"{ORDERS}/{created['order_token']}").get_json()["delivery_code"]


def test_entregar_pedido_de_tienda_pide_codigo(admin, client, make_product, fake_pey, send_webhook, frozen):
    created = paid_shop_order(client, make_product, send_webhook, fake_pey)
    url = f"/api/pedidos/{created['folio']}/estado"
    missing = admin.patch(url, json={"estado": "entregado"})
    assert missing.status_code == 400 and missing.get_json()["code"] == "DELIVERY_CODE_REQUIRED"
    assert missing.get_json()["error"] == "Pide al cliente su código de entrega."
    real = _code(client, created)
    wrong = "0000" if real != "0000" else "1111"
    bad = admin.patch(url, json={"estado": "entregado", "codigoEntrega": wrong})
    assert bad.status_code == 400 and bad.get_json()["code"] == "DELIVERY_CODE_INVALID"
    assert bad.get_json()["error"] == "El código de entrega no coincide."
    short = admin.patch(url, json={"estado": "entregado", "sinCodigoMotivo": "no"})
    assert short.status_code == 400
    ok = admin.patch(url, json={"estado": "entregado", "codigoEntrega": real})
    assert ok.status_code == 200 and ok.get_json()["pedido"]["estado"] == "entregado"
    assert ok.get_json()["pedido"]["requiereCodigoEntrega"] is False


def test_entregar_sin_codigo_con_motivo_deja_nota(admin, client, make_product, fake_pey, send_webhook, frozen):
    created = paid_shop_order(client, make_product, send_webhook, fake_pey)
    ok = admin.patch(
        f"/api/sales/{created['order_number']}/status",
        json={"status": "entregado", "skip_code_reason": "El cliente no tenía su celular"},
    )
    assert ok.status_code == 200
    assert "Entregado sin código: El cliente no tenía su celular" in ok.get_json()["notes"]


def test_codigo_via_api_sales(admin, client, make_product, fake_pey, send_webhook, frozen):
    created = paid_shop_order(client, make_product, send_webhook, fake_pey)
    url = f"/api/sales/{created['order_number']}/status"
    assert admin.patch(url, json={"status": "entregado"}).get_json()["code"] == "DELIVERY_CODE_REQUIRED"
    wrong = "0000" if _code(client, created) != "0000" else "1111"
    assert admin.patch(url, json={"status": "entregado", "delivery_code": wrong}).get_json()["code"] == "DELIVERY_CODE_INVALID"
    ok = admin.patch(url, json={"status": "entregado", "delivery_code": _code(client, created)})
    assert ok.status_code == 200 and ok.get_json()["order_status"] == "Entregado"


def test_pedido_de_mostrador_no_pide_codigo(admin, new_sale, fake_pey):
    sale = new_sale(method="manual", customer={"name": "Ana", "phone": "5598765432"})["sale"]
    response = admin.patch(f"/api/sales/{sale['id']}/status", json={"status": "entregado"})
    assert response.status_code == 200 and response.get_json()["order_status"] == "Entregado"


def test_entregado_es_final(admin, client, make_product, fake_pey, send_webhook, frozen):
    created = paid_shop_order(client, make_product, send_webhook, fake_pey)
    admin.patch(
        f"/api/sales/{created['order_number']}/status",
        json={"status": "entregado", "delivery_code": _code(client, created)},
    )
    for status in ("taller", "listo", "entregado"):
        response = admin.patch(f"/api/sales/{created['order_number']}/status", json={"status": status})
        assert response.status_code == 409 and response.get_json()["code"] == "INVALID_TRANSITION"
        assert response.get_json()["error"] == "El pedido ya se entregó; ya no cambia de estado."
    legacy = admin.patch(f"/api/pedidos/{created['folio']}/estado", json={"estado": "taller"})
    assert legacy.status_code == 409
    cancel = admin.post(f"/api/sales/{created['order_number']}/cancel", json={"reason": "Ya no lo quiere"})
    assert cancel.status_code == 409 and cancel.get_json()["code"] == "INVALID_TRANSITION"


def test_pedido_que_se_recoge_no_va_en_ruta(admin, new_sale, fake_pey):
    sale = new_sale(method="manual")["sale"]
    response = admin.patch(f"/api/sales/{sale['id']}/status", json={"status": "envio"})
    assert response.status_code == 400 and response.get_json()["code"] == "INVALID_TRANSITION"
    assert response.get_json()["error"] == "Un pedido que se recoge en el local no va en ruta."
    address = {"street": "Amsterdam 88", "neighborhood": "Condesa", "postal_code": "06100"}
    shipped = new_sale(method="manual", delivery={"type": "delivery", "address": address})["sale"]
    assert admin.patch(f"/api/sales/{shipped['id']}/status", json={"status": "envio"}).status_code == 200


# --- Serializador del panel ----------------------------------------------------------------
def test_pedido_del_panel_trae_canal_direccion_y_lineas(admin, client, make_product, fake_pey, send_webhook, frozen):
    address = {
        "street": "Amsterdam 88", "interior": "3B", "neighborhood": "Condesa", "borough": "Cuauhtémoc",
        "postal_code": "06100", "references": "Portón negro", "receiver_name": "Eva", "receiver_phone": "5512345678",
    }
    created = paid_shop_order(
        client, make_product, send_webhook, fake_pey,
        items=[{"custom": {"roses": 12, "paper": "marfil"}, "extras": [{"clave": "perlas"}], "qty": 1}],
        delivery={"type": "delivery", "address": address, "scheduled_at": at(18, 16)},
    )
    pedido = next(p for p in admin.get("/api/pedidos").get_json() if p["folio"] == created["folio"])
    assert pedido["canal"] == "tienda" and pedido["requiereCodigoEntrega"] is True
    assert pedido["entregaProgramada"] == "2026-12-18T22:00:00Z"
    assert pedido["direccionDetalle"] == {
        "calle": "Amsterdam 88", "interior": "3B", "colonia": "Condesa", "alcaldia": "Cuauhtémoc", "cp": "06100",
        "referencias": "Portón negro", "recibe": "Eva", "telRecibe": "5512345678",
    }
    (line,) = pedido["lineas"]
    assert line["personalizado"] is True and line["piezas"] == 12 and line["cantidad"] == 1
    assert line["colorPapel"] == "Traslúcido Marfil" and line["extras"] == ["Corona de Perlas Artesanal"]
    assert line["total"] == line["precioUnitario"] > 0 and line["imagenUrl"] is None
    assert {"colorRosas", "colorRosas2", "colorPapel2", "colorMono"} <= set(line)


def test_pedido_de_mostrador_sin_direccion(admin, new_sale, fake_pey):
    new_sale(method="manual")
    (pedido,) = admin.get("/api/pedidos").get_json()
    assert pedido["canal"] == "mostrador" and pedido["direccionDetalle"] is None
    assert pedido["requiereCodigoEntrega"] is False and pedido["entregaProgramada"] is None
    assert pedido["lineas"][0]["personalizado"] is False and pedido["lineas"][0]["nombre"]
