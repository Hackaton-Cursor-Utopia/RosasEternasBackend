"""Productos, catálogos y POST /api/uploads/image."""

from __future__ import annotations

import io
from decimal import Decimal

import pytest
from botocore.exceptions import EndpointConnectionError
from PIL import Image
from sqlalchemy import select

from app.extensions import db
from app.integrations import storage as app_storage
from app.models import CatalogoDescriptivo, Producto


def _png() -> io.BytesIO:
    buffer = io.BytesIO()
    Image.new("RGB", (50, 50), "red").save(buffer, format="PNG")
    buffer.seek(0)
    return buffer


def test_crear_producto_calcula_precio_final(admin):
    response = admin.post("/api/products", json={"name": "Ramo", "price_net": "301.72", "stock": 5})
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert (body["tax_rate"], body["tax_amount"], body["price_final"]) == ("0.16", "48.28", "350.00")
    assert body["precioUnitario"] == 350 and body["montoAnticipo"] == 175 and body["estado"] == "activo"
    assert body["sku"].startswith("RE-") and body["is_active"] is True


def test_crear_con_el_formato_del_front(app, admin):
    response = admin.post(
        "/api/products",
        json={
            "nombre": "Ramo San Valentín", "descripcion": "x", "precioUnitario": 850, "piezas": 24,
            "ocasion": "san-valentin", "coleccion": "clasicos", "image_url": None, "stock": 2,
            "estado": "activo",
        },
    )
    assert response.status_code == 201, response.get_json()
    body = response.get_json()
    assert body["price_net"] == "732.76" and body["precioUnitario"] == 850
    assert body["ocasion"] == "san-valentin" and body["coleccion"] == "clasicos" and body["piezas"] == 24
    assert body["tipo"] == "arreglo" and isinstance(body["id"], str)
    with app.app_context():
        assert db.session.get(Producto, int(body["id"])).preciosiniva == Decimal("732.76")


def test_agotado_desde_el_front(admin):
    body = admin.post(
        "/api/products", json={"nombre": "R", "precioUnitario": 100, "estado": "agotado", "stock": 3}
    ).get_json()
    assert (body["stock"], body["estado"], body["badge"]) == (0, "agotado", "Agotado")
    back = admin.put(f"/api/products/{body['id']}", json={"stock": 4, "estado": "activo"}).get_json()
    assert (back["stock"], back["estado"], back["badge"]) == (4, "activo", None)


@pytest.mark.parametrize(
    "body",
    [
        {"price_net": "1.00", "stock": 1},
        {"name": "x", "stock": 1},
        {"name": "x", "price_net": "0", "stock": 1},
        {"name": "x", "price_net": "-1", "stock": 1},
        {"name": "x", "price_net": "1.001", "stock": 1},
        {"name": "x", "price_net": "1.00", "stock": -1},
        {"name": "x", "price_net": "1.00", "tax_rate": "2"},
        {"name": "x", "price_net": "1.00", "image_url": "javascript:alert(1)"},
        {"name": "x", "price_net": "1.00", "ocasion": "no-existe"},
        {"name": "x" * 151, "price_net": "1.00"},
    ],
)
def test_validacion_de_productos(admin, body):
    response = admin.post("/api/products", json=body)
    assert response.status_code == 400, response.get_json()
    assert response.get_json()["code"] == "VALIDATION_ERROR"


def test_sku_duplicado_409(admin, make_product):
    make_product(sku="DE-001")
    response = admin.post("/api/products", json={"name": "x", "price_net": "1.00", "sku": "DE-001"})
    assert response.status_code == 409


def test_catalogo_publico_solo_activos(client, admin, make_product):
    active = make_product(name="Activo")
    hidden = make_product(name="Oculto", activo=False)
    public = client.get("/api/products").get_json()
    assert [p["id"] for p in public] == [str(active)]
    assert client.get(f"/api/products/{hidden}").status_code == 404
    assert len(admin.get("/api/products").get_json()) == 2
    assert [p["id"] for p in admin.get("/api/products?active=false").get_json()] == [str(hidden)]
    assert admin.get(f"/api/products/{hidden}").status_code == 200


def test_put_parcial_y_desactivar(admin, make_product):
    product_id = make_product()
    body = admin.put(f"/api/products/{product_id}", json={"stock": 10}).get_json()
    assert body["stock"] == 10 and body["name"] == "Ramo Café Toffee" and body["price_net"] == "301.72"
    off = admin.put(f"/api/products/{product_id}", json={"is_active": False}).get_json()
    assert off["is_active"] is False and off["estado"] == "inactivo"
    assert admin.delete(f"/api/products/{product_id}").status_code == 405  # no hay DELETE (D13)
    assert admin.put("/api/products/999999", json={"stock": 1}).status_code == 404


def test_cambiar_precio_no_altera_ventas_pasadas(admin, new_sale):
    data = new_sale()
    admin.put(f"/api/products/{data['product_id']}", json={"price_net": "500.00", "name": "Otro"})
    sale = admin.get(f"/api/sales/{data['sale']['id']}").get_json()
    assert sale["total"] == "700.00" and sale["items"][0]["name"] == "Ramo Café Toffee"


def test_upload_sube_con_storage_de_jose(admin, fake_s3):
    response = admin.post(
        "/api/uploads/image", data={"imagen": (_png(), "foto.png")}, content_type="multipart/form-data"
    )
    assert response.status_code == 201, response.get_json()
    url = response.get_json()["url"]
    assert url.startswith("https://pub-test.r2.dev/products/") and url.endswith(".webp")
    assert next(iter(fake_s3.objects.values()))["ContentType"] == "image/webp"


@pytest.mark.parametrize("name", ["archivo.jpg", "malo.html"])
def test_upload_invalido_400(admin, fake_s3, name):
    data = {"imagen": (io.BytesIO(b"<script>no es una imagen</script>"), name)}
    response = admin.post("/api/uploads/image", data=data, content_type="multipart/form-data")
    assert response.status_code == 400 and response.get_json()["code"] == "INVALID_IMAGE"
    assert not fake_s3.objects


def test_upload_sin_archivo_400(admin, fake_s3):
    assert admin.post("/api/uploads/image", data={}, content_type="multipart/form-data").status_code == 400


def test_upload_demasiado_grande_413(admin, fake_s3):
    data = {"imagen": (io.BytesIO(b"0" * (7 * 1024 * 1024)), "g.jpg")}
    response = admin.post("/api/uploads/image", data=data, content_type="multipart/form-data")
    assert response.status_code == 413 and response.get_json()["code"] == "PAYLOAD_TOO_LARGE"


def test_upload_sin_r2_503_y_no_guarda_en_disco(app, admin, fake_s3):
    app.config["R2_ACCOUNT_ID"] = ""
    response = admin.post(
        "/api/uploads/image", data={"imagen": (_png(), "foto.png")}, content_type="multipart/form-data"
    )
    assert response.status_code == 503 and response.get_json()["code"] == "STORAGE_UNAVAILABLE"
    assert not fake_s3.objects


def test_upload_fallo_de_r2_503(admin, monkeypatch):
    class Broken:
        def put_object(self, **kwargs):
            raise EndpointConnectionError(endpoint_url="https://r2.invalid")

    monkeypatch.setattr(app_storage, "get_client", lambda: Broken())
    response = admin.post(
        "/api/uploads/image", data={"imagen": (_png(), "foto.png")}, content_type="multipart/form-data"
    )
    assert response.status_code == 503


def test_cambiar_imagen_borra_la_vieja(admin, make_product, fake_s3):
    old = "https://pub-test.r2.dev/products/vieja.webp"
    product_id = make_product(imageurl=old)
    response = admin.put(
        f"/api/products/{product_id}", json={"image_url": "https://pub-test.r2.dev/products/nueva.webp"}
    )
    assert response.status_code == 200 and fake_s3.deleted == ["products/vieja.webp"]


def test_no_borra_una_imagen_que_usa_otro_producto(admin, make_product, fake_s3):
    shared = "https://pub-test.r2.dev/products/compartida.webp"
    first = make_product(imageurl=shared)
    make_product(imageurl=shared)
    admin.put(f"/api/products/{first}", json={"image_url": None})
    assert fake_s3.deleted == []


def test_si_r2_falla_al_borrar_el_cambio_se_guarda(admin, make_product, monkeypatch):
    def broken():
        raise RuntimeError("sin R2")

    monkeypatch.setattr(app_storage, "get_client", broken)
    product_id = make_product(imageurl="https://pub-test.r2.dev/products/v.webp")
    response = admin.put(f"/api/products/{product_id}", json={"image_url": None})
    assert response.status_code == 200 and response.get_json()["image_url"] is None


def test_catalogos_agrupados(client):
    body = client.get("/api/catalogos").get_json()
    assert {"ColoresRosas", "Listones", "Papeles", "Extras", "Ocasiones", "Colecciones"} <= set(body)
    extra = body["Extras"][0]
    assert extra["clave"] == "perlas" and extra["precioextra"] == 150 and extra["activo"] is True
    assert client.get("/api/catalogos/coloresrosa").get_json()[0]["categoria"] == "ColoresRosas"
    assert client.get("/api/catalogos/nada").get_json() == []


def test_catalogos_alta_edicion_y_baja(app, client, admin):
    created = admin.post("/api/catalogos/Extras", json={"nombre": "Moño Extra", "precioextra": 50})
    assert created.status_code == 201, created.get_json()
    item = created.get_json()
    assert item["clave"] == "mono-extra" and item["precioextra"] == 50
    again = admin.post("/api/catalogos/Extras", json={"nombre": "Moño Extra"}).get_json()
    assert again["clave"] == "mono-extra-1"

    url = f"/api/catalogos/items/{item['id']}"
    assert admin.put(url, json={"activo": False}).get_json()["activo"] is False
    assert item["id"] not in [i["id"] for i in client.get("/api/catalogos/Extras").get_json()]
    assert item["id"] in [i["id"] for i in admin.get("/api/catalogos/Extras").get_json()]
    assert admin.put(url, json={"activo": True, "precioExtra": "60.50"}).get_json()["precioextra"] == 60.5
    assert admin.delete(url).get_json()["ok"] is True
    with app.app_context():
        saved = db.session.scalar(
            select(CatalogoDescriptivo).where(CatalogoDescriptivo.riddescriptivo == item["id"])
        )
        assert saved.activo is False


@pytest.mark.parametrize(
    "body",
    [{}, {"nombre": ""}, {"nombre": "x", "precioextra": -1}, {"nombre": "x", "valorhex": "rojo"},
     {"nombre": "x", "image_url": "javascript:x"}],
)
def test_catalogos_validacion(admin, body):
    assert admin.post("/api/catalogos/Extras", json=body).status_code == 400


def test_catalogo_desconocido_404(admin):
    assert admin.post("/api/catalogos/Inventado", json={"nombre": "x"}).status_code == 404
