"""Lo que piden las pantallas: Clientes, Historial, Imprimir QR y Punto de venta."""

from __future__ import annotations

from datetime import timedelta

from sqlalchemy import update

from app.extensions import db
from app.models import Pedido
from app.timeutil import utcnow

from conftest import deposit_body, qr_event


def _age(app, sale_id: int, days: int) -> None:
    with app.app_context():
        db.session.execute(
            update(Pedido).where(Pedido.ridpedido == sale_id).values(fechapedido=utcnow() - timedelta(days=days))
        )
        db.session.commit()


# --- Historial ----------------------------------------------------------------------
def test_historial_por_periodo_hoy_semana_mes(app, admin, new_sale, fake_pey):
    today = new_sale(method="manual")["sale"]["id"]
    old = new_sale(method="manual")["sale"]["id"]
    _age(app, old, 70)

    def ids(period):
        body = admin.get(f"/api/sales?period={period}").get_json()
        return {s["id"] for s in body["items"]}, body["summary"]

    assert ids("today")[0] == {today} and ids("week")[0] >= {today} and ids("month")[0] >= {today}
    assert old not in ids("month")[0]
    everything = admin.get("/api/sales").get_json()
    assert {s["id"] for s in everything["items"]} == {today, old}
    # Los totales vienen del servidor: cuentas, total e IVA trasladado del filtro.
    summary = admin.get("/api/sales?period=today").get_json()["summary"]
    assert summary["count"] == 1 and summary["total"] == "700.00" and summary["tax_total"] == "96.56"
    assert admin.get("/api/sales?period=ayer").status_code == 400
    csv = admin.get("/api/sales/export.csv?by=sale&period=today")
    assert csv.status_code == 200 and csv.get_data(as_text=True).count("\n") == 2  # encabezado + 1 venta


# --- Clientes y saldos --------------------------------------------------------------
def test_buscar_clientes_por_nombre_y_telefono(admin, new_sale, fake_pey, send_webhook):
    data = new_sale(**deposit_body(30, phone="5512345678"))
    deposit = data["payment"]
    send_webhook(qr_event(amount=deposit["amount"], tx="01B", qr_id=deposit["codi_qr_id"], sale_id=data["sale"]["id"]))
    by_phone = admin.get("/api/customers?phone=5512").get_json()
    assert [c["phone"] for c in by_phone["items"]] == ["5512345678"]
    assert admin.get("/api/customers?phone=55%201234%205678").get_json()["total"] == 1
    assert admin.get("/api/customers?phone=5599").get_json()["total"] == 0
    assert admin.get("/api/customers?q=55 1234").get_json()["total"] == 1
    assert admin.get("/api/customers?q=laura").get_json()["total"] == 1
    assert admin.get("/api/customers/balances?q=55-1234").get_json()["summary"]["customers"] == 1
    assert admin.get("/api/sales?q=55 1234").get_json()["total"] == 1


def test_saldos_y_detalle_del_cliente(admin, new_sale, fake_pey, send_webhook):
    data = new_sale(**deposit_body(30))
    deposit = data["payment"]
    send_webhook(qr_event(amount=deposit["amount"], tx="01D", qr_id=deposit["codi_qr_id"], sale_id=data["sale"]["id"]))
    pending = admin.get("/api/customers/balances?status=pending").get_json()
    assert pending["summary"] == {"customers": 1, "balance": "490.00"}
    customer_id = pending["items"][0]["customer"]["id"]
    detail = admin.get(f"/api/customers/{customer_id}").get_json()
    sale = detail["sales"][0]
    assert sale["folio"] == data["sale"]["folio"] and sale["items"][0]["qty"] == 2
    payment = detail["payments"][0]
    assert payment["kind"] == "deposit" and payment["paid_at"] and payment["folio"] == sale["folio"]
    assert detail["totals"]["balance"] == "490.00"
    # Cobrar el saldo por QR desde la ficha.
    rest = admin.post(f"/api/sales/{sale['id']}/payments", json={"method": "qr"})
    assert rest.status_code == 201 and rest.get_json()["payment"]["amount"] == "490.00"


# --- Imprimir QR --------------------------------------------------------------------
def test_datos_para_imprimir_el_qr_de_un_cobro(admin, new_sale, fake_pey):
    data = new_sale(**deposit_body(30))
    payment_id = data["payment"]["id"]
    body = admin.get(f"/api/payments/{payment_id}/print-data").get_json()
    assert body["qr_string"] == data["payment"]["qr_string"] and body["amount"] == data["payment"]["amount"]
    assert body["folio"] == data["sale"]["folio"] and body["customer_name"] == "Laura Pérez"
    assert body["items"] == [{"name": "Ramo Café Toffee", "qty": 2}] and body["expires_at"]
    assert admin.get("/api/payments/9999/print-data").status_code == 404


def test_no_hay_datos_de_impresion_si_no_hay_qr_vigente(admin, new_sale, fake_pey):
    manual = new_sale(charge={"method": "manual", "manual_method": "cash"})
    response = admin.get(f"/api/payments/{manual['payment']['id']}/print-data")
    assert response.status_code == 409 and response.get_json()["code"] == "SALE_NOT_PAYABLE"


def test_qr_imprimible_por_arreglo_con_detalle_y_busqueda(admin, make_product, fake_pey):
    product_id = make_product(name="Ramo Lavanda Silvestre")
    qr = admin.post("/api/printable-qrs", json={"product_id": product_id}).get_json()
    assert qr["product_sku"] and "product_image_url" in qr and qr["amount"] == "350.00"
    assert admin.get(f"/api/printable-qrs/{qr['id']}").get_json()["qr_string"] == qr["qr_string"]
    assert admin.get("/api/printable-qrs/999").status_code == 404
    assert len(admin.get("/api/printable-qrs?q=lavanda").get_json()["items"]) == 1
    assert admin.get("/api/printable-qrs?q=otro").get_json()["items"] == []


# --- Punto de venta -----------------------------------------------------------------
def test_cotizacion_del_pos_trae_los_anticipos_de_30_y_50(admin, make_product, fake_pey):
    product_id = make_product()
    body = {"items": [{"product_id": product_id, "qty": 2},
                      {"express": {"name": "Ramo por encargo", "unit_price": "450.00", "save_to_inventory": True}}]}
    quote = admin.post("/api/shop/quote", json=body).get_json()
    assert quote["total"] == "1150.00"
    assert quote["deposit_options"] == [{"percent": 30, "amount": "345.00"}, {"percent": 50, "amount": "575.00"}]


def test_venta_express_se_guarda_en_inventario_y_anticipo_otro_monto(admin, fake_pey):
    body = {"items": [{"express": {"name": "Ramo por encargo", "unit_price": "450.00", "save_to_inventory": True}}],
            "payment_plan": "deposit", "deposit": {"type": "amount", "value": "120"},
            "customer": {"name": "Laura Pérez", "phone": "5512345678"}, "charge": {"method": "qr"}}
    response = admin.post("/api/sales", json=body)
    assert response.status_code == 201, response.get_json()
    data = response.get_json()
    assert data["sale"]["channel"] == "express" and data["payment"]["amount"] == "120.00"
    product_id = data["sale"]["items"][0]["product_id"]
    assert product_id is not None
    saved = admin.get(f"/api/products/{product_id}").get_json()
    assert saved["name"] == "Ramo por encargo" and saved["price_final"] == "450.00"


def test_venta_con_varios_renglones(admin, make_product, fake_pey):
    first, second = make_product(name="A"), make_product(name="B", price_net="387.93")
    body = {"items": [{"product_id": first, "qty": 2}, {"product_id": second, "qty": 1},
                      {"custom": {"roses": 12}, "qty": 1}], "charge": {"method": "qr"}}
    sale = admin.post("/api/sales", json=body).get_json()["sale"]
    assert [i["line_total"] for i in sale["items"]] == ["700.00", "450.00", "348.00"]
    assert sale["total"] == "1498.00"
