"""POST /api/sales (D7, 4.2, 4.3), consultas, filtros y venta express."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select

from app.extensions import db
from app.integrations.pey_client import PeyError
from app.models import (
    DetallePedido,
    DetallePersonalizacion,
    Pago,
    Pedido,
    Producto,
    Sujeto,
)
from app.timeutil import to_local, utcnow

from conftest import deposit_body


def _count(app, model) -> int:
    with app.app_context():
        return db.session.scalar(select(func.count()).select_from(model))


def test_crear_venta_recalcula_precios(app, admin, make_product, fake_pey):
    product_id = make_product()
    response = admin.post(
        "/api/sales",
        json={
            # El precio y el total que mande el cliente se ignoran.
            "items": [{"product_id": product_id, "qty": 2, "unit_price": "1.00", "price": 1}],
            "total": "2.00",
            "charge": {"method": "qr"},
        },
    )
    assert response.status_code == 201, response.get_json()
    sale = response.get_json()["sale"]
    assert (sale["subtotal"], sale["tax_total"], sale["total"]) == ("603.44", "96.56", "700.00")
    assert (sale["amount_paid"], sale["balance"]) == ("0.00", "700.00")
    assert sale["status"] == "pending" and sale["payment_status"] == "pending"
    assert sale["channel"] == "pos" and sale["customer"]["walk_in"] is True
    assert sale["folio"].startswith("DE-") and len(sale["folio"]) <= 20
    item = sale["items"][0]
    assert item["from_stock"] is True and item["unit_price"] == "350.00" and item["stock_taken"] == 0
    # El stock se descuenta con el primer pago, no al crear.
    with app.app_context():
        assert db.session.get(Producto, product_id).stock == 5


def test_qr_se_crea_con_los_datos_del_cobro(app, new_sale, fake_pey):
    data = new_sale()
    sale, payment = data["sale"], data["payment"]
    call = fake_pey.qr_calls[0]
    assert call["amount"] == Decimal("700.00")
    assert call["num_ref"] == sale["id"] and payment["num_ref"] == str(sale["id"])
    assert call["concept"] == f"Dulce Eternidad #{sale['id']}" and len(call["concept"]) <= 40
    assert call["expiration_seconds"] == 15 * 60
    assert call["metadata"] == {"saleId": sale["id"], "paymentId": payment["id"], "folio": sale["folio"]}
    assert payment["codi_qr_id"] == call["id"] and payment["qr_string"].startswith('{"TYP"')
    assert payment["status"] == "pending" and payment["kind"] == "full" and payment["expires_at"].endswith("Z")
    with app.app_context():
        stored = db.session.get(Pago, payment["id"])
        assert stored.codiqrid == call["id"] and stored.qrstring == payment["qr_string"]
        assert timedelta(minutes=14) < stored.venceen - utcnow() <= timedelta(minutes=15)


def test_get_devuelve_qr_mientras_este_vigente(app, admin, new_sale):
    data = new_sale()
    url = f"/api/sales/{data['sale']['id']}"
    assert admin.get(url).get_json()["payments"][0]["qr_string"]
    with app.app_context():
        db.session.get(Pago, data["payment"]["id"]).venceen = utcnow() - timedelta(seconds=1)
        db.session.commit()
    assert admin.get(url).get_json()["payments"][0]["qr_string"] is None


def test_price_changed_409(app, admin, make_product, fake_pey):
    product_id = make_product()
    response = admin.post(
        "/api/sales",
        json={"items": [{"product_id": product_id, "qty": 2}], "expected_total": "999.99"},
    )
    assert response.status_code == 409
    body = response.get_json()
    assert body["code"] == "PRICE_CHANGED" and body["details"]["totals"]["total"] == "700.00"
    assert _count(app, Pedido) == 0 and fake_pey.qr_calls == []


def test_out_of_stock_suma_renglones_repetidos(app, admin, make_product, fake_pey):
    product_id = make_product(stock=3)
    response = admin.post(
        "/api/sales",
        json={"items": [{"product_id": product_id, "qty": 2}, {"product_id": product_id, "qty": 2}]},
    )
    assert response.status_code == 409 and response.get_json()["code"] == "OUT_OF_STOCK"
    assert response.get_json()["details"] == {"product_id": product_id, "available": 3, "requested": 4}
    assert _count(app, Pedido) == 0


def test_encargo_no_valida_stock(admin, make_product, fake_pey):
    product_id = make_product(stock=0)
    response = admin.post(
        "/api/sales", json={"items": [{"product_id": product_id, "qty": 2, "made_to_order": True}]}
    )
    assert response.status_code == 201
    assert response.get_json()["sale"]["items"][0]["from_stock"] is False


def test_producto_inactivo_404(admin, make_product, fake_pey):
    product_id = make_product(activo=False)
    response = admin.post("/api/sales", json={"items": [{"product_id": product_id, "qty": 1}]})
    assert response.status_code == 404


@pytest.mark.parametrize(
    "item",
    [{"qty": 1}, {"product_id": 1, "custom": {"roses": 3}}, {"product_id": 1, "qty": 0},
     {"product_id": 1, "qty": 100}, {"express": {"name": "x", "unit_price": "-5"}}],
)
def test_renglones_invalidos_400(admin, make_product, fake_pey, item):
    make_product()
    response = admin.post("/api/sales", json={"items": [item]})
    assert response.status_code == 400, response.get_json()


@pytest.mark.parametrize("price", ["0", "10.001", "NaN", "Infinity", "1e20"])
def test_precio_express_invalido(app, admin, fake_pey, price):
    response = admin.post(
        "/api/sales", json={"items": [{"express": {"name": "Ramo", "unit_price": price}}]}
    )
    assert response.status_code == 400, response.get_json()
    assert _count(app, Pedido) == 0


def test_express_guarda_en_inventario(app, admin, fake_pey):
    response = admin.post(
        "/api/sales",
        json={
            "items": [
                {"express": {"name": "Ramo personalizado rojo", "unit_price": "450.00",
                             "save_to_inventory": True}, "qty": 1}
            ]
        },
    )
    assert response.status_code == 201, response.get_json()
    sale = response.get_json()["sale"]
    item = sale["items"][0]
    assert sale["channel"] == "express" and sale["total"] == "450.00"
    assert item["from_stock"] is False and item["unit_price"] == "450.00"
    assert item["unit_price_net"] == "387.93"
    with app.app_context():
        product = db.session.get(Producto, item["product_id"])
        assert product.stock == 0 and product.preciosiniva == Decimal("387.93")


def test_express_precio_sin_iva(app, admin, fake_pey):
    """El renglón express recibe el precio SIN IVA; el servidor calcula IVA y total."""
    response = admin.post(
        "/api/sales",
        json={"items": [{"express": {"name": "Ramo por encargo", "unit_price_net": "300.00",
                                     "save_to_inventory": True}, "qty": 2}]},
    )
    assert response.status_code == 201, response.get_json()
    sale = response.get_json()["sale"]
    item = sale["items"][0]
    assert sale["subtotal"] == "600.00" and sale["tax_total"] == "96.00" and sale["total"] == "696.00"
    assert item["unit_price_net"] == "300.00" and item["unit_price"] == "348.00"
    with app.app_context():
        assert db.session.get(Producto, item["product_id"]).preciosiniva == Decimal("300.00")


def test_express_sin_iva_redondea_por_renglon(admin, fake_pey):
    # 99.99 * 1.16 = 115.9884 -> 115.99; IVA = 115.99 - 99.99 = 16.00.
    response = admin.post(
        "/api/sales", json={"items": [{"express": {"name": "Ramo", "unit_price_net": "99.99"}}]}
    )
    sale = response.get_json()["sale"]
    assert sale["total"] == "115.99" and sale["tax_total"] == "16.00" and sale["subtotal"] == "99.99"


def test_express_cotiza_sin_iva(admin):
    response = admin.post(
        "/api/shop/quote", json={"items": [{"express": {"name": "Ramo", "unit_price_net": "300"}}]}
    )
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["subtotal"] == "300.00" and body["tax_total"] == "48.00" and body["total"] == "348.00"


@pytest.mark.parametrize(
    "express",
    [
        {"name": "Ramo"},  # falta el precio
        {"name": "Ramo", "unit_price_net": "300", "unit_price": "348"},  # los dos
        {"name": "Ramo", "unit_price_net": "0"},
        {"name": "Ramo", "unit_price_net": "-1"},
        {"name": "Ramo", "unit_price_net": "10.001"},
        {"name": "Ramo", "unit_price_net": "1e20"},
    ],
)
def test_express_precio_sin_iva_invalido(app, admin, fake_pey, express):
    response = admin.post("/api/sales", json={"items": [{"express": express}]})
    assert response.status_code == 400, response.get_json()
    assert _count(app, Pedido) == 0


def test_express_sin_guardar_no_crea_producto(app, admin, fake_pey):
    response = admin.post(
        "/api/sales", json={"items": [{"express": {"name": "Ramo", "unit_price": "450.00"}}]}
    )
    assert response.status_code == 201
    assert response.get_json()["sale"]["items"][0]["product_id"] is None
    assert _count(app, Producto) == 0


def test_anticipo_exige_cliente(app, admin, make_product, fake_pey):
    response = admin.post(
        "/api/sales",
        json={
            "payment_plan": "deposit",
            "deposit_amount": "100.00",
            "items": [{"product_id": make_product(), "qty": 1}],
        },
    )
    assert response.status_code == 400 and response.get_json()["code"] == "VALIDATION_ERROR"
    assert _count(app, Pedido) == 0


@pytest.mark.parametrize("amount", ["0", "350.00", "400.00", "-1"])
def test_anticipo_fuera_de_rango(admin, make_product, fake_pey, amount):
    response = admin.post(
        "/api/sales",
        json={
            "payment_plan": "deposit",
            "deposit_amount": amount,
            "customer": {"name": "Laura", "phone": "5512345678"},
            "items": [{"product_id": make_product(), "qty": 1}],
        },
    )
    assert response.status_code == 400, response.get_json()


@pytest.mark.parametrize("phone", ["12345", "55123456789", "55 1234 567", "abcdefghij"])
def test_telefono_10_digitos(admin, make_product, fake_pey, phone):
    body = deposit_body(phone=phone)
    body["items"] = [{"product_id": make_product(), "qty": 1}]
    assert admin.post("/api/sales", json=body).status_code == 400


def test_anticipo_con_push(app, new_sale, fake_pey):
    data = new_sale(qty=1, method="push", **deposit_body())
    sale, payment = data["sale"], data["payment"]
    assert sale["payment_plan"] == "deposit" and sale["deposit_amount"] == "105.00"
    assert sale["customer"]["phone"] == "5512345678"
    assert payment["kind"] == "deposit" and payment["method"] == "codi_push"
    assert payment["push_phone_masked"] == "55****5678" and payment["qr_string"] is None
    call = fake_pey.push_calls[0]
    assert call["phone"] == "5512345678" and call["amount"] == Decimal("105.00")
    assert call["expiration_seconds"] >= 360
    with app.app_context():
        assert db.session.get(Pago, payment["id"]).codiqrid == call["id"]


def test_anticipo_reutiliza_cliente_por_telefono(app, new_sale):
    first = new_sale(qty=1, **deposit_body())
    body = deposit_body()
    body["customer"]["name"] = "Laura P."
    second = new_sale(qty=1, **body)
    assert first["sale"]["customer"]["id"] == second["sale"]["customer"]["id"]
    assert second["sale"]["customer"]["name"] == "Laura P."
    with app.app_context():
        assert db.session.scalar(
            select(func.count()).select_from(Sujeto).where(Sujeto.telefono == "5512345678")
        ) == 1


@pytest.mark.parametrize("error", [PeyError("pey caído", status=503, retriable=True), PeyError("tiempo", retriable=True)])
def test_pey_falla_no_deja_nada(app, admin, fake_pey, error):
    fake_pey.fail_create = error
    response = admin.post(
        "/api/sales",
        json={
            **deposit_body(),
            "items": [{"express": {"name": "Nuevo", "unit_price": "450.00", "save_to_inventory": True}}],
        },
    )
    assert response.status_code == 503 and response.get_json()["code"] == "PEY_UNAVAILABLE"
    for model in (Pedido, DetallePedido, Pago, Producto):
        assert _count(app, model) == 0, model.__name__
    with app.app_context():
        assert db.session.scalar(select(Sujeto).where(Sujeto.telefono == "5512345678")) is None


def test_pey_rechaza_502(admin, make_product, fake_pey):
    fake_pey.fail_create = PeyError("pey respondió 400.", status=400)
    response = admin.post("/api/sales", json={"items": [{"product_id": make_product()}]})
    assert response.status_code == 502 and response.get_json()["code"] == "PEY_REJECTED"


def test_tope_de_pruebas_pey_max_amount(app, admin, make_product, fake_pey):
    app.config["PEY_MAX_AMOUNT"] = "0.01"
    response = admin.post("/api/sales", json={"items": [{"product_id": make_product()}]})
    assert response.status_code == 400 and response.get_json()["code"] == "PEY_MAX_AMOUNT"
    assert _count(app, Pedido) == 0


def test_cobro_de_un_centavo_con_tope(app, admin, fake_pey):
    app.config["PEY_MAX_AMOUNT"] = "0.01"
    response = admin.post(
        "/api/sales", json={"items": [{"express": {"name": "Prueba", "unit_price": "0.01"}}]}
    )
    assert response.status_code == 201, response.get_json()
    assert response.get_json()["payment"]["amount"] == "0.01"


def test_ramo_personalizado_con_tarifa_extras_y_envio(app, admin, fake_pey):
    response = admin.post(
        "/api/sales",
        json={
            "items": [
                {"custom": {"roses": 12, "ribbon": "morado"}, "extras": [{"key": "perlas"}],
                 "dedication": {"to": "Ana", "from": "Luis", "message": "Felicidades"}}
            ],
            "delivery": {"type": "delivery", "address": {
                "street": "Álvaro Obregón 150", "neighborhood": "Roma Norte", "postal_code": "06700"}},
        },
    )
    assert response.status_code == 201, response.get_json()
    sale = response.get_json()["sale"]
    # 12 x $25 = $300 + IVA = $348; perlas $150 + IVA = $174; envío $120 (configuración).
    assert sale["subtotal"] == "300.00" and sale["extras_total"] == "150.00"
    assert sale["tax_total"] == "72.00" and sale["shipping_cost"] == "120.00"
    assert sale["total"] == "642.00"
    parts = ("subtotal", "extras_total", "tax_total", "shipping_cost")
    assert sum(Decimal(sale[p]) for p in parts) == Decimal(sale["total"])
    item = sale["items"][0]
    assert item["personalization"]["price_per_rose"] == "25.00" and item["personalization"]["ribbon_id"]
    assert item["extras"][0]["name"] == "Corona de Perlas Artesanal"
    assert item["dedication"] == {"to": "Ana", "from": "Luis", "message": "Felicidades"}
    assert sale["delivery"]["type"] == "delivery" and sale["delivery"]["address"]["postal_code"] == "06700"


def test_tarifa_de_once_rosas(admin, fake_pey):
    response = admin.post("/api/sales", json={"items": [{"custom": {"roses": 11}}]})
    assert response.get_json()["sale"]["total"] == "382.80"


def test_costo_de_envio_sale_de_la_configuracion(app, admin, make_product, fake_pey):
    from app.services import settings

    with app.app_context():
        settings.set_value(settings.SHIPPING_KEY, "85.50")
        db.session.commit()
    response = admin.post(
        "/api/sales",
        json={
            "items": [{"product_id": make_product()}],
            "delivery": {"type": "delivery", "address": {"street": "x", "neighborhood": "y", "postal_code": "06700"}},
        },
    )
    assert response.get_json()["sale"]["total"] == "435.50"


def test_recoger_en_sucursal_sin_sucursales_crea_mostrador(app, admin, make_product, fake_pey):
    from sqlalchemy import delete

    from app.models import Sucursal

    with app.app_context():
        db.session.execute(delete(Sucursal))
        db.session.commit()
    response = admin.post("/api/sales", json={"items": [{"product_id": make_product()}]})
    assert response.status_code == 201
    assert response.get_json()["sale"]["delivery"]["branch"]["name"] == "Mostrador"


def test_sin_cobro_queda_pendiente(admin, new_sale, fake_pey):
    data = new_sale(method="none")
    assert data["payment"] is None and data["sale"]["status"] == "pending"
    assert fake_pey.qr_calls == []


def test_manual_paga_y_descuenta_stock(app, admin, new_sale):
    data = new_sale(method="manual")
    sale, payment = data["sale"], data["payment"]
    assert payment["method"] == "manual" and payment["manual_method"] == "cash"
    assert payment["status"] == "paid" and payment["counted"] is True
    assert (sale["status"], sale["payment_status"], sale["balance"]) == ("paid", "paid", "0.00")
    assert sale["settled_at"] and sale["stock_committed_at"]
    with app.app_context():
        assert db.session.get(Producto, data["product_id"]).stock == 3


def test_manual_desactivado(app, admin, make_product, fake_pey):
    app.config["ALLOW_MANUAL_PAYMENTS"] = False
    response = admin.post(
        "/api/sales", json={"items": [{"product_id": make_product()}], "charge": {"method": "manual"}}
    )
    assert response.status_code == 409 and _count(app, Pedido) == 0


def test_get_sale_404(admin):
    response = admin.get("/api/sales/999999")
    assert response.status_code == 404 and response.get_json()["code"] == "NOT_FOUND"


def test_listado_filtros_y_resumen(app, admin, new_sale):
    paid = new_sale(method="manual", qty=1)["sale"]
    unpaid = new_sale(qty=2)["sale"]  # sin pago: no existe para el taller
    partial = new_sale(qty=1, method="manual", **deposit_body())["sale"]

    def ids(query: str) -> set[int]:
        response = admin.get(f"/api/sales?{query}")
        assert response.status_code == 200, response.get_json()
        return {item["id"] for item in response.get_json()["items"]}

    today = to_local(utcnow()).date()
    assert unpaid["id"] not in ids("")
    assert ids("") == {paid["id"], partial["id"]}
    assert ids("status=paid") == {paid["id"]}
    assert ids("status=pending") == {partial["id"]}
    assert ids("payment_status=partial") == {partial["id"]}
    assert ids("channel=pos") == ids("") and ids("channel=shop") == set()
    assert ids(f"customer_id={partial['customer']['id']}") == {partial["id"]}
    assert ids("q=laura") == {partial["id"]} and ids(f"q={paid['folio']}") == {paid["id"]}
    assert ids("q=%25") == set()  # el comodín se trata como texto
    assert ids(f"from={today}&to={today}") == ids("")
    assert ids(f"to={today - timedelta(days=1)}") == set()
    assert ids("needs_review=true") == set()

    body = admin.get("/api/sales?limit=2").get_json()
    assert body["total"] == 2 and len(body["items"]) == 2
    assert body["summary"] == {
        "count": 2, "total": "700.00", "tax_total": "96.56",
        "amount_paid": "455.00", "balance": "245.00",
    }


def test_filtro_por_dia_local(app, admin, new_sale):
    """Una venta a las 23:30 de CDMX cuenta ese día aunque en UTC ya sea el siguiente."""
    from datetime import datetime, timezone

    sale = new_sale(method="manual")["sale"]
    with app.app_context():
        db.session.get(Pedido, sale["id"]).fechapedido = datetime(2026, 12, 2, 5, 30, tzinfo=timezone.utc)
        db.session.commit()
    assert admin.get("/api/sales?from=2026-12-01&to=2026-12-01").get_json()["total"] == 1
    assert admin.get("/api/sales?from=2026-12-02&to=2026-12-02").get_json()["total"] == 0


def test_estado_operativo(admin, new_sale):
    sale = new_sale(method="manual")["sale"]
    response = admin.patch(f"/api/sales/{sale['id']}/status", json={"status": "listo"})
    assert response.status_code == 200 and response.get_json()["order_status"] == "Listo"
    assert admin.get("/api/sales?order_status=Listo").get_json()["total"] == 1
    assert admin.patch(f"/api/sales/{sale['id']}/status", json={"status": "x"}).status_code == 400


def test_personalizacion_guardada(app, admin, fake_pey):
    admin.post("/api/sales", json={"items": [{"custom": {"roses": 3}}]})
    with app.app_context():
        saved = db.session.scalar(select(DetallePersonalizacion))
        assert saved.cantidadrosas == 3 and saved.precioporrosa == Decimal("30.00")
