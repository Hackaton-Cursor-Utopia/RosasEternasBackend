"""GET /api/dashboard: resumen del panel, solo lectura, calculado en el servidor."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from decimal import Decimal

from sqlalchemy import select, update

from app.extensions import db
from app.models import Pago, Pedido, Producto
from app.timeutil import local_day_start, to_local, utcnow

from conftest import deposit_body, next_slot, paid_transaction, qr_event

URL = "/api/dashboard"


def _get(admin):
    response = admin.get(URL)
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def test_requiere_sesion(client):
    assert client.get(URL).status_code == 401


def test_sin_datos_todo_en_cero(admin):
    data = _get(admin)
    for key in ("today", "week", "month"):
        assert data["sales"][key]["count"] == 0
        assert data["sales"][key]["total"] == data["sales"][key]["amount_paid"] == "0.00"
        assert data["sales"][key]["average_ticket"] == "0.00"
    assert data["receivable"] == {"customers": 0, "balance": "0.00"}
    assert data["tax_month"]["tax"] == "0.00" and data["tax_month"]["payments"] == 0
    assert data["reviews"] == {"count": 0, "items": []}
    assert data["orders"]["by_status"] == {"pending": 0, "workshop": 0, "ready": 0, "en_route": 0}
    assert data["orders"]["upcoming_deliveries"] == [] and data["orders"]["overdue_deliveries"] == 0
    assert data["inventory"]["out_of_stock"] == 0 and data["inventory"]["low_stock"] == 0
    assert data["top_products_month"] == []


def test_ventas_cobro_iva_y_saldos(app, admin, new_sale, make_product):
    product = make_product(name="Ramo Uno", stock=10)
    paid = new_sale(product_id=product, qty=2, method="manual")  # $700 pagados
    deposit = new_sale(product_id=product, qty=2, method="manual", **deposit_body())  # anticipo de $210
    new_sale(product_id=product, qty=1)  # QR sin pagar: no es venta todavía
    cancelled = new_sale(product_id=product, qty=1, method="manual")
    assert admin.post(f"/api/sales/{cancelled['sale']['id']}/cancel", json={"reason": "prueba"}).status_code == 200

    data = _get(admin)
    today = data["sales"]["today"]
    assert today["count"] == 2
    assert today["total"] == "1400.00" and today["amount_paid"] == "910.00"
    assert today["average_ticket"] == "700.00"
    assert data["sales"]["week"]["count"] == data["sales"]["month"]["count"] == 2
    assert data["receivable"] == {"customers": 1, "balance": "490.00"}

    # IVA por pago recibido (como el CSV de contabilidad). Incluye los $350 de la venta
    # cancelada: el dinero se recibió y su IVA sigue siendo del mes.
    tax = data["tax_month"]
    assert tax["payments"] == 3 and tax["collected"] == "1260.00"
    assert Decimal(tax["base"]) + Decimal(tax["tax"]) == Decimal("1260.00")
    assert tax["tax"] == "173.81"  # 96.56 + 28.97 (210 de 700) + 48.28

    top = data["top_products_month"]
    assert top == [{"name": "Ramo Uno", "units": 4, "revenue": "1400.00"}]
    assert paid["sale"]["id"] != deposit["sale"]["id"]


def test_semana_y_mes_dejan_fuera_lo_anterior(app, admin, new_sale):
    old = new_sale(method="manual")
    recent = new_sale(method="manual")
    local_today = to_local(utcnow()).date()
    last_month = local_day_start(local_today.replace(day=1)) - timedelta(days=3)
    with app.app_context():
        db.session.execute(
            update(Pedido).where(Pedido.ridpedido == int(old["sale"]["id"])).values(fechapedido=last_month)
        )
        db.session.commit()
    data = _get(admin)
    assert data["sales"]["today"]["count"] == data["sales"]["month"]["count"] == 1
    assert data["sales"]["today"]["total"] == "700.00"
    assert recent["sale"]["id"] != old["sale"]["id"]


def test_pedidos_por_estado_y_entregas(app, admin, new_sale):
    past = utcnow() - timedelta(days=3)
    ids = []
    for when, name in ((True, "Ana"), (False, "Beto"), (None, "Cleo")):
        body = {"customer": {"name": name, "phone": f"55{len(ids)}1234567"}}
        if when is not None:
            body["delivery"] = {"type": "pickup", "scheduled_at": next_slot()}
        ids.append(new_sale(method="manual", **body)["sale"]["id"])
    with app.app_context():  # el panel no admite horarios pasados: Beto se atrasó después
        db.session.execute(update(Pedido).where(Pedido.ridpedido == ids[1]).values(fechaentregaprogramada=past))
        db.session.commit()
    assert admin.patch(f"/api/sales/{ids[0]}/status", json={"status": "taller"}).status_code == 200
    assert admin.patch(f"/api/sales/{ids[2]}/status", json={"status": "entregado"}).status_code == 200

    orders = _get(admin)["orders"]
    assert orders["by_status"] == {"pending": 1, "workshop": 1, "ready": 0, "en_route": 0}
    assert orders["total"] == 2 and orders["overdue_deliveries"] == 1
    assert [d["customer"] for d in orders["upcoming_deliveries"]] == ["Ana"]
    assert orders["upcoming_deliveries"][0]["order_status"] == "Taller"
    assert orders["upcoming_deliveries"][0]["delivery_type"] == "pickup"


def test_pago_en_revision(app, admin, new_sale, fake_pey, send_webhook):
    data = new_sale(qty=2)  # $700 por QR
    event = qr_event(amount="650.00", tx="tx-menos", qr_id=data["payment"]["codi_qr_id"], sale_id=data["sale"]["id"])
    assert send_webhook(event).status_code == 200
    reviews = _get(admin)["reviews"]
    assert reviews["count"] == 1
    item = reviews["items"][0]
    assert item["reason"] == "amount_mismatch" and item["expected"] == "700.00" and item["received"] == "650.00"
    assert item["sale_id"] == data["sale"]["id"] and item["customer"]

    admin.post(f"/api/payments/{item['payment_id']}/review", json={"decision": "reject"})
    assert _get(admin)["reviews"]["count"] == 0


def test_inventario_agotados_y_stock_bajo(admin, make_product):
    make_product(name="Sin piezas", stock=0)
    make_product(name="Una pieza", stock=1)
    make_product(name="Tres piezas", stock=3)
    make_product(name="Cuatro piezas", stock=4)
    make_product(name="Inactivo", stock=0, activo=False)
    inventory = _get(admin)["inventory"]
    assert inventory["out_of_stock"] == 1 and inventory["low_stock"] == 2 and inventory["low_threshold"] == 3
    assert [(i["name"], i["stock"]) for i in inventory["attention_items"]] == [
        ("Sin piezas", 0),
        ("Una pieza", 1),
        ("Tres piezas", 3),
    ]


def test_es_de_solo_lectura(app, admin, new_sale):
    new_sale(method="manual")
    with app.app_context():
        before = (db.session.scalar(select(Pedido.actualizadoen)), db.session.query(Pago).count())
    _get(admin)
    with app.app_context():
        assert (db.session.scalar(select(Pedido.actualizadoen)), db.session.query(Pago).count()) == before
