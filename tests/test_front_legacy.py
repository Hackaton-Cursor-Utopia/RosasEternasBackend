"""Contrato del front actual (/api/pedidos y /api/pagos), con sus mismos cuerpos."""

from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest
from sqlalchemy import func, select, update

from app.extensions import db, limiter
from app.integrations.pey_client import PeyError
from app.models import Pago, Pedido, Producto
from app.timeutil import utcnow

from conftest import next_slot, qr_event


def checkout(folio="DE-261201-7K3Q", **changes) -> dict:
    """Lo que manda CheckoutPage.tsx (los montos son los que calculó el navegador)."""
    body = {
        "id": "uuid-del-navegador", "folio": folio, "fecha": "1 dic 2026", "clienteNombre": "Ana López",
        "clienteTelefono": "525598765432", "productoNombre": "Ramo Café Toffee", "productoPiezas": 12,
        "entrega": "recoger", "direccion": "Av. Té 950, Col. Granjas México, Iztacalco, C.P. 08400",
        "sucursalNombre": "Local Dulce Eternidad (UPIICSA)", "modalidad": "completo",
        "total": 1, "pagadoHoy": 1, "saldoRestante": 0, "estado": "entregado", "referencia": "HBE-X",
        "estadoPago": "pagado", "fechaEntrega": next_slot(),
    }
    body.update(changes)
    return body


def web_order(client) -> str:
    """Pedido anónimo del checkout; devuelve el folio que asignó el servidor."""
    response = client.post("/api/pedidos", json=checkout())
    assert response.status_code == 201, response.get_json()
    return response.get_json()["folio"]


def express(folio="DE-EX-1234", **changes) -> dict:
    """Lo que manda VendedorExpress.tsx al registrar una venta de mostrador."""
    body = checkout(folio, clienteNombre="Cliente Mostrador", clienteTelefono="55 4912 8840",
                    tipoVenta="existencia", direccion="Mostrador Atelier Roma Norte",
                    sucursalNombre="Atelier Roma Norte", colorRosas="Rojo", colorPapel="Papel Coreano de Exhibición",
                    colorMono="Listón de Mostrador", notaInterna="Venta directa")
    body.update(changes)
    return body


def _count(app, model) -> int:
    with app.app_context():
        return db.session.scalar(select(func.count()).select_from(model))


def test_checkout_publico_recalcula_todo(app, client, make_product, fake_pey):
    make_product()
    response = client.post("/api/pedidos", json=checkout())
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    # Sin sesión el folio lo pone el servidor.
    assert body["folio"].startswith("DE-") and body["folio"] != "DE-261201-7K3Q" and body["total"] == 350
    assert body["pagadoHoy"] == 350 and body["saldoRestante"] == 0  # lo que toca pagar
    assert body["montoPagado"] == 0 and body["estadoPago"] == "pendiente" and body["estado"] == "taller"
    assert body["clienteTelefono"] == "525598765432" and body["sucursalNombre"].startswith("Local Dulce Eternidad")
    assert fake_pey.qr_calls == fake_pey.push_calls == []
    with app.app_context():
        order = db.session.scalar(select(Pedido))
        assert (order.canal, order.montopagado, order.estadopago) == ("TiendaWeb", Decimal("0"), "pending")


def test_checkout_con_envio_separa_la_direccion(app, client, make_product):
    make_product()
    direccion = "Av. Álvaro Obregón 150 , Col. Roma Norte, C.P. 06700. Ref: Fachada blanca"
    body = client.post("/api/pedidos", json=checkout(entrega="envio", direccion=direccion)).get_json()
    assert body["total"] == 470 and "Col. Roma Norte, C.P. 06700" in body["direccion"]


def test_checkout_anticipo_respeta_la_decision_de_la_tienda(app, client, make_product):
    make_product()
    rejected = client.post("/api/pedidos", json=checkout(modalidad="anticipo"))
    assert rejected.status_code == 400 and _count(app, Pedido) == 0
    app.config["SHOP_ALLOW_DEPOSIT"] = True
    limiter.reset()
    body = client.post("/api/pedidos", json=checkout(modalidad="anticipo")).get_json()
    assert (body["modalidad"], body["pagadoHoy"], body["saldoRestante"]) == ("anticipo", 175, 175)


def test_ramo_personalizado_usa_la_tarifa_del_servidor(client, fake_pey):
    body = client.post(
        "/api/pedidos",
        json=checkout(productoNombre="Ramo Personalizado 12 Rosas (Vino Tinto Real)", productoPiezas=12,
                      total=850),
    ).get_json()
    assert body["total"] == 348 and body["productoPiezas"] == 12


def test_arreglo_desconocido_404(app, client):
    response = client.post("/api/pedidos", json=checkout(productoNombre="Algo que no existe"))
    assert response.status_code == 404 and _count(app, Pedido) == 0


def test_folio_repetido_409(admin, make_product):
    make_product()
    assert admin.post("/api/pedidos", json=express()).status_code == 201
    assert admin.post("/api/pedidos", json=express()).status_code == 409


def test_checkout_publico_exige_telefono(client, make_product):
    make_product()
    assert client.post("/api/pedidos", json=checkout(clienteTelefono="123")).status_code == 400


def test_checkout_publico_tiene_limite(client, make_product):
    make_product(stock=50)
    statuses = [client.post("/api/pedidos", json=checkout(f"DE-LIM-{i:04d}")).status_code for i in range(6)]
    assert statuses == [201] * 5 + [429]


def test_vendedor_express_no_queda_pagado_sin_pago(app, admin, make_product):
    make_product()
    body = admin.post("/api/pedidos", json=express(estadoPago="pagado")).get_json()
    assert body["estadoPago"] == "pendiente" and body["montoPagado"] == 0
    assert body["tipoVenta"] == "existencia" and body["clienteNombre"] == "Cliente de mostrador"
    assert body["colorRosas"] == "Rojo" and body["colorMono"] == "Listón de Mostrador"
    assert _count(app, Pago) == 0


def test_listado_solo_con_sesion(client, admin, make_product):
    make_product()
    admin.post("/api/pedidos", json=express())
    assert client.get("/api/pedidos").status_code == 401
    pedidos = admin.get("/api/pedidos").get_json()
    assert pedidos[0]["folio"] == "DE-EX-1234" and pedidos[0]["pagadoHoy"] == 0
    assert pedidos[0]["saldoRestante"] == 350


def test_cambiar_estado(admin, make_product):
    make_product()
    admin.post("/api/pedidos", json=express(entrega="envio", direccion="Amsterdam 88, Col. Condesa, C.P. 06100"))
    response = admin.patch("/api/pedidos/de-ex-1234/estado", json={"estado": "envio"})
    assert response.get_json()["pedido"]["estado"] == "envio"
    assert admin.patch("/api/pedidos/DE-NADA/estado", json={"estado": "listo"}).status_code == 404


def test_liquidar_crea_un_pago_manual(app, client, admin, make_product):
    product_id = make_product()
    admin.post("/api/pedidos", json=express())
    assert client.post("/api/pedidos/DE-EX-1234/liquidar").status_code == 401
    response = admin.post("/api/pedidos/DE-EX-1234/liquidar")
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["ok"] is True and body["pedido"]["saldoRestante"] == 0
    assert body["pedido"]["estadoPago"] == "pagado" and body["pedido"]["fechaPago"]
    with app.app_context():
        payment = db.session.scalar(select(Pago))
        assert (payment.metodopago, payment.canalcobro, payment.estado) == ("Efectivo", "Manual", "Pagado")
        assert payment.montorecibido == Decimal("350.00") and payment.peytransactionid is None
        assert db.session.get(Producto, product_id).stock == 4
    again = admin.post("/api/pedidos/DE-EX-1234/liquidar")
    assert again.status_code == 200 and again.get_json()["paymentId"] is None
    assert _count(app, Pago) == 1


def test_liquidar_respeta_pagos_manuales_desactivados(app, admin, make_product):
    make_product()
    admin.post("/api/pedidos", json=express())
    app.config["ALLOW_MANUAL_PAYMENTS"] = False
    assert admin.post("/api/pedidos/DE-EX-1234/liquidar").status_code == 409
    assert _count(app, Pago) == 0


def test_push_desde_la_tienda(app, client, make_product, fake_pey):
    make_product()
    request = {"folio": web_order(client), "telefono": "525598765432", "monto": 0.01}
    response = client.post("/api/pagos/solicitar-codi", json=request)
    assert response.status_code == 200, response.get_json()
    body = response.get_json()
    assert body["estatus"] == "SOLICITUD_ENVIADA" and body["montoCobrado"] == 350  # monto del servidor
    assert "5598765432" not in body["mensaje"]
    # Un segundo clic inmediato no manda otra notificación.
    assert client.post("/api/pagos/solicitar-codi", json=request).get_json()["paymentId"] == body["paymentId"]
    assert len(fake_pey.push_calls) == 1
    with app.app_context():
        db.session.execute(update(Pago).values(fechapago=utcnow() - timedelta(seconds=90)))
        db.session.commit()
    # Tras el minuto, la tienda pública solo reenvía 1 push por teléfono cada 30 min (3 dic 2026).
    again = client.post("/api/pagos/solicitar-codi", json=request)
    assert again.status_code == 429, again.get_json()
    assert 0 < again.get_json()["details"]["retry_after_seconds"] <= 1800
    assert len(fake_pey.push_calls) == 1


@pytest.mark.parametrize(
    "folio,telefono", [(None, "5511111111"), ("DE-NO-EXISTE", "5598765432")]
)
def test_push_solo_al_telefono_del_pedido(client, make_product, fake_pey, folio, telefono):
    make_product()
    real = web_order(client)
    request_body = {"folio": folio or real, "telefono": telefono, "monto": 350}
    assert client.post("/api/pagos/solicitar-codi", json=request_body).status_code == 404
    assert fake_pey.push_calls == []


def test_push_no_simula_exito_si_pey_falla(app, client, make_product, fake_pey):
    make_product()
    folio = web_order(client)
    fake_pey.fail_create = PeyError("caído", retriable=True)
    response = client.post("/api/pagos/solicitar-codi", json={"folio": folio, "telefono": "5598765432"})
    assert response.status_code == 503 and _count(app, Pago) == 0


def test_qr_exige_pedido_registrado_y_sesion(app, client, admin, make_product, fake_pey):
    make_product()
    body = {"folio": "DE-EX-1234", "monto": 350, "concepto": "Cobro"}
    assert client.post("/api/pagos/solicitar-qr", json=body).status_code == 401
    assert admin.post("/api/pagos/solicitar-qr", json=body).status_code == 404
    assert fake_pey.qr_calls == []
    admin.post("/api/pedidos", json=express())
    response = admin.post("/api/pagos/solicitar-qr", json=body)
    assert response.status_code == 200, response.get_json()
    data = response.get_json()
    assert data["qrString"] and data["codiQrId"] and data["montoCobrado"] == 350
    too_much = admin.post("/api/pagos/solicitar-qr", json={**body, "monto": 351})
    assert too_much.status_code == 409


def test_estado_de_un_folio_desconocido(client):
    unknown = client.get("/api/pagos/estado/DE-NADA").get_json()
    assert unknown == {"folio": "DE-NADA", "estatus": "PENDIENTE", "monto": 0}


def test_mostrador_sin_cliente_no_admite_anticipo(admin, make_product, fake_pey):
    make_product()
    admin.post("/api/pedidos", json=express())
    response = admin.post("/api/pagos/solicitar-qr", json={"folio": "DE-EX-1234", "monto": 100})
    assert response.status_code == 400 and fake_pey.qr_calls == []


def test_estado_aprobado_tras_el_webhook(client, make_product, fake_pey, send_webhook):
    make_product()
    folio = web_order(client)
    push = client.post(
        "/api/pagos/solicitar-codi", json={"folio": folio, "telefono": "5598765432"}
    ).get_json()
    assert client.get(f"/api/pagos/estado/{folio}").get_json()["estatus"] == "PENDIENTE"
    event = qr_event(amount="350.00", tx=push["pushId"], qr_id="", sale_id=1)
    event["type"] = "codi.pn.payment_received"
    del event["codiQrId"]
    assert send_webhook(event).get_json()["result"] == "applied"
    status = client.get(f"/api/pagos/estado/{folio}").get_json()
    assert status["estatus"] == "APROBADO" and status["monto"] == 350 and status["fechaPago"]
    assert "clienteNombre" not in status


def test_qr_vigente_se_reutiliza(admin, make_product, fake_pey):
    make_product()
    admin.post("/api/pedidos", json=express())
    body = {"folio": "DE-EX-1234"}
    first = admin.post("/api/pagos/solicitar-qr", json=body).get_json()
    again = admin.post("/api/pagos/solicitar-qr", json=body).get_json()
    assert again["paymentId"] == first["paymentId"] and again["qrString"] == first["qrString"]
    assert len(fake_pey.qr_calls) == 1


def test_dos_clics_simultaneos_mandan_una_sola_notificacion(app, client, make_product, fake_pey):
    from concurrent.futures import ThreadPoolExecutor

    make_product()
    request = {"folio": web_order(client), "telefono": "5598765432"}

    def click(_):
        return app.test_client().post("/api/pagos/solicitar-codi", json=request).status_code

    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(click, range(4))) == [200] * 4
    assert len(fake_pey.push_calls) == 1


def test_sucursal_vieja_cae_en_la_sucursal_por_defecto(app, client, make_product, fake_pey):
    """Un navegador con el nombre anterior ("Atelier Coyoacán") no rompe: usa la sucursal vigente."""
    make_product()
    payload = checkout()
    payload["sucursalNombre"] = "Atelier Coyoacán (Matriz)"
    response = client.post("/api/pedidos", json=payload)
    assert response.status_code == 201, response.get_json()
    assert response.get_json()["sucursalNombre"] == "Local Dulce Eternidad (UPIICSA)"
