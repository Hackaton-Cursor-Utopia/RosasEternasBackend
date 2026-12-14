"""Tienda pública (D11): catálogo, pedido, estado por token y límites."""

from __future__ import annotations

import hashlib
from datetime import timedelta

import pytest
from sqlalchemy import func, select, update

from app.extensions import db, limiter
from app.models import Pago, Pedido, Sujeto
from app.services.customers import get_or_create_by_phone
from app.timeutil import utcnow
from conftest import with_slot

ORDERS = "/api/shop/orders"
CUSTOMER = {"name": "Ana López", "phone": "5598765432"}


def _order(client, product_id, **body):
    payload = {
        "items": [{"product_id": product_id, "qty": 1}],
        "customer": CUSTOMER,
        "acepta_privacidad": True,
    }
    payload.update(body)
    return client.post(ORDERS, json=with_slot(client, payload))


def _count(app, model) -> int:
    with app.app_context():
        return db.session.scalar(select(func.count()).select_from(model))


def test_catalogo_solo_activos_con_stock_y_sin_datos_internos(client, make_product):
    visible = make_product(name="Disponible")
    make_product(name="Agotado", stock=0)
    make_product(name="Inactivo", activo=False)
    items = client.get("/api/shop/products").get_json()["items"]
    assert [i["id"] for i in items] == [visible]
    assert items[0]["price"] == "350.00" and items[0]["available"] is True
    assert not {"stock", "price_net", "sku", "cost"} & set(items[0])


def test_catalogo_incluye_la_clave_de_la_ocasion(app, client, make_product):
    from app.models import CatalogoDescriptivo, CatalogoMaestro

    with app.app_context():
        item_id = db.session.scalar(
            select(CatalogoDescriptivo.riddescriptivo)
            .join(CatalogoMaestro, CatalogoMaestro.ridcatalogo == CatalogoDescriptivo.ridcatalogo)
            .where(CatalogoMaestro.nombrecatalogo == "Ocasiones", CatalogoDescriptivo.clave == "san-valentin")
        )
    con = make_product(name="Con ocasión", ridocasion=item_id)
    sin = make_product(name="Sin ocasión")
    items = {i["id"]: i for i in client.get("/api/shop/products").get_json()["items"]}
    assert items[con]["occasion"] == "san-valentin"
    assert items[sin]["occasion"] is None


def test_pedido_con_qr(app, client, make_product, fake_pey):
    response = _order(client, make_product(), expected_total="350.00")
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    token = body["order_token"]
    assert len(token) >= 30 and body["total"] == "350.00" and token in body["status_url"]
    assert body["payment"]["method"] == "codi_qr" and body["payment"]["qr_string"]
    with app.app_context():
        order = db.session.scalar(select(Pedido))
        assert order.canal == "TiendaWeb" and order.origencontacto == "Web"
        assert order.tokenseguimiento == hashlib.sha256(token.encode()).hexdigest() != token


def test_pedido_con_push(client, make_product, fake_pey):
    response = _order(client, make_product(), pay_method="push")
    assert response.status_code == 201
    payment = response.get_json()["payment"]
    assert payment["method"] == "codi_push" and payment["qr_string"] is None
    assert payment["push_phone_masked"] == "55****5432"
    assert fake_pey.push_calls[0]["phone"] == CUSTOMER["phone"]


@pytest.mark.parametrize(
    "body",
    [
        {"customer": {"name": "x", "phone": "123"}},
        {"items": []},
        {"items": [{"express": {"name": "gratis", "unit_price": "0.01"}}]},
        {"items": [{"product_id": 1, "made_to_order": True}]},
        {"pay_method": "manual"},
        {"pay_method": "none"},
    ],
)
def test_pedido_invalido(app, client, make_product, fake_pey, body):
    response = _order(client, make_product(), **body)
    assert response.status_code == 400, response.get_json()
    assert _count(app, Pedido) == 0


def test_precio_y_total_del_cliente_se_ignoran(client, make_product, fake_pey):
    response = _order(client, make_product(), total="1.00")
    assert response.get_json()["total"] == "350.00"
    assert str(fake_pey.qr_calls[0]["amount"]) == "350.00"


def test_sin_stock_409(client, make_product, fake_pey):
    response = _order(client, make_product(stock=0))
    assert response.status_code == 409 and response.get_json()["code"] == "OUT_OF_STOCK"


def test_no_sobrescribe_cliente_existente(app, client, make_product, fake_pey):
    with app.app_context():
        get_or_create_by_phone(name="Nombre Verdadero", phone=CUSTOMER["phone"])
        db.session.commit()
    assert _order(client, make_product()).status_code == 201
    with app.app_context():
        saved = db.session.scalar(select(Sujeto).where(Sujeto.telefono == CUSTOMER["phone"]))
        assert saved.nombrecompleto == "Nombre Verdadero"


def test_tienda_solo_pago_completo(app, client, make_product, fake_pey):
    response = _order(client, make_product(), payment_plan="deposit")
    assert response.status_code == 400 and _count(app, Pedido) == 0
    app.config["SHOP_ALLOW_DEPOSIT"] = True
    allowed = _order(client, make_product(), payment_plan="deposit")
    assert allowed.status_code == 201 and allowed.get_json()["payment"]["amount"] == "175.00"


def test_estado_por_token_sin_datos_sensibles(client, make_product, fake_pey):
    token = _order(client, make_product()).get_json()["order_token"]
    response = client.get(f"{ORDERS}/{token}")
    assert response.status_code == 200
    body = response.get_json()
    assert "customer_first_name" not in body and body["status"] == "pending"
    assert body["items"] == [{"name": "Ramo Café Toffee", "qty": 1, "unit_price": "350.00", "extras": []}]
    assert body["payment"]["qr_string"] and body["can_retry"] is False
    raw = response.get_data(as_text=True)
    assert "López" not in raw and CUSTOMER["phone"] not in raw


@pytest.mark.parametrize("token", ["x", "token-inventado-pero-largo", "a" * 200])
def test_token_invalido_404(client, token):
    response = client.get(f"{ORDERS}/{token}")
    assert response.status_code == 404 and response.get_json()["code"] == "NOT_FOUND"


def test_reintento_solo_sin_cobro_vigente(app, client, make_product, fake_pey):
    token = _order(client, make_product()).get_json()["order_token"]
    url = f"{ORDERS}/{token}/payments"
    assert client.post(url, json={"pay_method": "qr"}).status_code == 409
    with app.app_context():
        db.session.execute(update(Pago).values(venceen=utcnow() - timedelta(minutes=1)))
        db.session.commit()
    status = client.get(f"{ORDERS}/{token}").get_json()
    assert status["can_retry"] is True and status["payment"] is None
    response = client.post(url, json={"pay_method": "qr"})
    assert response.status_code == 201 and response.get_json()["payment"]["amount"] == "350.00"


def test_estado_pagado_tras_webhook(app, client, make_product, fake_pey, send_webhook):
    from conftest import qr_event

    token = _order(client, make_product()).get_json()["order_token"]
    send_webhook(qr_event(amount="350.00", tx="01SHOP", qr_id=fake_pey.qr_calls[0]["id"]))
    body = client.get(f"{ORDERS}/{token}").get_json()
    assert body["status"] == "paid" and body["balance"] == "0.00" and body["payment"] is None
    again = client.post(f"{ORDERS}/{token}/payments", json={})
    assert again.status_code == 409 and again.get_json()["code"] == "SALE_NOT_PAYABLE"


def test_limite_de_pedidos_429(client, make_product, fake_pey):
    product_id = make_product()
    statuses = [_order(client, product_id).status_code for _ in range(6)]
    assert statuses == [201] * 5 + [429]


def test_limite_de_notificaciones_por_telefono(app, client, make_product, fake_pey):
    """Tienda pública: 1 push por teléfono cada 30 min (antes 3 cada 10)."""
    product_id = make_product(stock=50)
    first = _order(client, product_id, pay_method="push", items=[{"product_id": product_id, "qty": 1}])
    assert first.status_code == 201
    limiter.reset()  # otro origen: el límite por teléfono sigue
    response = _order(client, product_id, pay_method="push", items=[{"product_id": product_id, "qty": 2}])
    body = response.get_json()
    assert response.status_code == 429 and body["code"] == "RATE_LIMITED"
    assert 0 < body["details"]["retry_after_seconds"] <= 1800
    assert len(fake_pey.push_calls) == 1
    assert _count(app, Pedido) == 1
    # El QR sigue disponible para ese mismo teléfono.
    assert _order(client, product_id, pay_method="qr", items=[{"product_id": product_id, "qty": 3}]).status_code == 201


def test_push_de_la_tienda_se_libera_a_los_30_minutos(app, client, make_product, fake_pey):
    from app.models import WebhookEvento

    product_id = make_product(stock=50)
    assert _order(client, product_id, pay_method="push").status_code == 201
    with app.app_context():
        db.session.execute(update(WebhookEvento).values(recibidoen=utcnow() - timedelta(minutes=31)))
        db.session.commit()
    items = [{"product_id": product_id, "qty": 2}]
    assert _order(client, product_id, pay_method="push", items=items).status_code == 201
    assert len(fake_pey.push_calls) == 2


def test_tope_diario_de_push_por_telefono(app, client, make_product, fake_pey):
    from app.models import WebhookEvento

    product_id = make_product(stock=50)
    for qty in (1, 2, 3):
        items = [{"product_id": product_id, "qty": qty}]
        assert _order(client, product_id, pay_method="push", items=items).status_code == 201
        with app.app_context():  # cada uno ocurrió hace más de 30 min pero menos de 24 h
            db.session.execute(update(WebhookEvento).values(recibidoen=utcnow() - timedelta(hours=2)))
            db.session.commit()
        limiter.reset()
    response = _order(client, product_id, pay_method="push", items=[{"product_id": product_id, "qty": 4}])
    assert response.status_code == 429 and "por día" in response.get_json()["error"]
    assert response.get_json()["details"]["retry_after_seconds"] > 3600
    assert len(fake_pey.push_calls) == 3


def test_tope_diario_de_push_por_ip(app, client, make_product, fake_pey):
    from app.models import WebhookEvento

    product_id = make_product(stock=50)
    app.config["SHOP_PUSH_PER_IP_DAILY"] = 2
    for number in range(2):  # teléfonos distintos desde la misma conexión
        body = {"items": [{"product_id": product_id, "qty": 1}],
                "customer": {"name": "Ana", "phone": f"559876543{number}"}, "pay_method": "push",
                "acepta_privacidad": True}
        assert client.post(ORDERS, json=with_slot(client, body)).status_code == 201
        limiter.reset()
    body = {"items": [{"product_id": product_id, "qty": 1}],
            "customer": {"name": "Ana", "phone": "5598765439"}, "pay_method": "push",
            "acepta_privacidad": True}
    response = client.post(ORDERS, json=with_slot(client, body))
    assert response.status_code == 429 and "conexión" in response.get_json()["error"]
    assert len(fake_pey.push_calls) == 2
    with app.app_context():  # nunca se guarda la IP en claro
        payloads = [str(p) for p in db.session.scalars(select(WebhookEvento.payload))]
        assert not any("127.0.0.1" in p for p in payloads)


def test_shop_allow_push_apagado(app, client, make_product, fake_pey):
    product_id = make_product()
    app.config["SHOP_ALLOW_PUSH"] = False
    response = _order(client, product_id, pay_method="push")
    assert response.status_code == 409 and response.get_json()["details"]["fields"] == {"pay_method": "qr"}
    assert fake_pey.push_calls == [] and _count(app, Pedido) == 0
    assert _order(client, product_id, pay_method="qr").status_code == 201


def test_el_panel_conserva_su_limite_de_push(app, admin, make_product, fake_pey):
    """Con sesión rige el límite de siempre: 3 cada 10 minutos por teléfono."""
    product_id = make_product(stock=50)
    codes = []
    for qty in (1, 2, 3, 4):
        body = {"items": [{"product_id": product_id, "qty": qty}],
                "customer": CUSTOMER, "charge": {"method": "push"}}
        codes.append(admin.post("/api/sales", json=body).status_code)
    assert codes == [201, 201, 201, 429] and len(fake_pey.push_calls) == 3


def test_ramo_personalizado_con_extras_envio_y_dedicatoria(admin, client, fake_pey):
    response = client.post(
        ORDERS,
        json=with_slot(client, {
            "items": [{
                "custom": {"roses": 12, "paper": "marfil"}, "extras": [{"clave": "perlas"}],
                "dedication": {"to": "Eva", "from": "Leo", "message": "Hola"},
            }],
            "customer": CUSTOMER,
            "delivery": {"type": "delivery", "address": {
                "street": "Amsterdam 88", "neighborhood": "Condesa", "postal_code": "06100"}},
            "acepta_privacidad": True,
        }),
    )
    assert response.status_code == 201, response.get_json()
    assert response.get_json()["total"] == "642.00"
    sale = admin.get(f"/api/sales/{response.get_json()['order_number']}").get_json()
    assert sale["channel"] == "shop"
    assert sale["items"][0]["dedication"] == {"to": "Eva", "from": "Leo", "message": "Hola"}
    assert sale["items"][0]["personalization"]["paper_id"] and sale["delivery"]["address"]["street"]


def test_anticipo_sin_cobro_con_total_minimo_no_rompe_el_listado(app, admin, fake_pey):
    from app.services import settings

    body = {
        "payment_plan": "deposit", "deposit_amount": "0.01", "customer": CUSTOMER,
        "items": [{"express": {"name": "mínimo", "unit_price": "0.02"}}], "charge": {"method": "none"},
    }
    assert admin.post("/api/sales", json=body).status_code == 201
    with app.app_context():
        settings.set_value(settings.DEPOSIT_PERCENT_KEY, "99")
        db.session.commit()
    assert admin.get("/api/pedidos").status_code == 200


QUOTE = "/api/shop/quote"


def test_cotizacion_desglosa_sin_crear_nada(app, client, make_product, fake_pey):
    product_id = make_product(stock=0)  # la cotización no valida stock
    response = client.post(
        QUOTE,
        json={
            "items": [
                {"custom": {"roses": 12}, "extras": [{"key": "perlas"}]},
                {"product_id": product_id, "qty": 2},
            ],
            "delivery_type": "delivery",
        },
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    custom, catalog = body["items"]
    assert custom["unit_price"] == custom["line_total"] == "348.00"
    assert custom["extras"] == [
        {"key": "perlas", "name": "Corona de Perlas Artesanal", "qty": 1, "line_total": "174.00"}
    ]
    assert (catalog["qty"], catalog["unit_price"], catalog["line_total"]) == (2, "350.00", "700.00")
    assert body["subtotal"] == "903.44" and body["extras_total"] == "150.00"
    assert body["tax_total"] == "168.56" and body["shipping_cost"] == "120.00" and body["total"] == "1342.00"
    assert (body["deposit_allowed"], body["deposit_percent"], body["deposit_amount"]) == (False, "50", None)
    assert fake_pey.qr_calls == fake_pey.push_calls == []
    for model in (Pedido, Pago, Sujeto):
        assert _count(app, model) == (1 if model is Sujeto else 0)  # solo el cliente de mostrador


def test_cotizacion_coincide_con_el_pedido(client, make_product, fake_pey):
    product_id = make_product()
    quote = client.post(QUOTE, json={"items": [{"product_id": product_id}]}).get_json()
    order = _order(client, product_id, expected_total=quote["total"])
    assert order.status_code == 201 and order.get_json()["total"] == quote["total"] == "350.00"


def test_cotizacion_con_anticipo_permitido(app, client, make_product):
    app.config["SHOP_ALLOW_DEPOSIT"] = True
    body = client.post(QUOTE, json={"items": [{"product_id": make_product()}]}).get_json()
    assert body["deposit_allowed"] is True and body["deposit_amount"] == "175.00"


def test_cotizacion_express_solo_con_sesion_y_sin_guardar(app, client, admin):
    from app.models import Producto

    body = {"items": [{"express": {"name": "Encargo", "unit_price": "450.00", "save_to_inventory": True}}]}
    assert client.post(QUOTE, json=body).status_code == 400
    response = admin.post(QUOTE, json=body)
    assert response.status_code == 200, response.get_json()
    assert response.get_json()["total"] == "450.00" and response.get_json()["deposit_amount"] == "225.00"
    assert _count(app, Producto) == 0


@pytest.mark.parametrize(
    "body,status",
    [({"items": []}, 400), ({"items": [{"product_id": 999999}]}, 404),
     ({"items": [{"custom": {"roses": 0}}]}, 400),
     ({"items": [{"custom": {"roses": 3}, "extras": [{"key": "no-existe"}]}]}, 400),
     ({"items": [{"custom": {"roses": 3}}], "delivery_type": "dron"}, 400)],
)
def test_cotizacion_errores(client, body, status):
    assert client.post(QUOTE, json=body).status_code == status


def test_cotizacion_tiene_limite(client, make_product):
    body = {"items": [{"product_id": make_product()}]}
    statuses = [client.post(QUOTE, json=body).status_code for _ in range(61)]
    assert statuses == [200] * 60 + [429]


# --- aviso de privacidad ------------------------------------------------------
@pytest.mark.parametrize("valor", [None, False, "no", 0], ids=["ausente", "falso", "texto", "cero"])
def test_pedido_sin_aceptar_privacidad_400(app, client, make_product, fake_pey, valor):
    body = {"items": [{"product_id": make_product(), "qty": 1}], "customer": CUSTOMER}
    if valor is not None:
        body["acepta_privacidad"] = valor
    response = client.post(ORDERS, json=with_slot(client, body))
    assert response.status_code == 400, response.get_json()
    data = response.get_json()
    assert "aviso de privacidad" in data["error"] and data["code"] == "VALIDATION_ERROR"
    assert "acepta_privacidad" in data["details"]["fields"]
    assert _count(app, Pedido) == 0 and not fake_pey.qr_calls and not fake_pey.push_calls


def test_pedido_aceptando_privacidad_201(client, make_product, fake_pey):
    assert _order(client, make_product()).status_code == 201


def test_el_punto_de_venta_no_pide_aviso_de_privacidad(admin, make_product, fake_pey):
    body = {
        "items": [{"product_id": make_product(), "qty": 1}],
        "customer": CUSTOMER,
        "charge": {"method": "qr"},
    }
    assert admin.post("/api/sales", json=body).status_code == 201


def test_el_libro_muestra_el_pedido_de_la_tienda_hasta_que_se_paga(
    client, admin, make_product, fake_pey, send_webhook
):
    from conftest import qr_event

    created = _order(client, make_product()).get_json()
    folio = created["folio"]
    folios = lambda url: [p["folio"] for p in admin.get(url).get_json()]  # noqa: E731
    assert folio not in folios("/api/pedidos")
    assert admin.get("/api/sales?channel=shop").get_json()["items"] == []
    send_webhook(qr_event(amount="350.00", tx="01LIBRO", qr_id=fake_pey.qr_calls[0]["id"]))
    assert folio in folios("/api/pedidos")
    assert [s["folio"] for s in admin.get("/api/sales?channel=shop").get_json()["items"]] == [folio]
