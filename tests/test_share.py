"""Vista previa al compartir: meta Open Graph en la SPA e imágenes 1200x630 (sin red)."""

from __future__ import annotations

import io

import pytest
from PIL import Image

from app.services import share

INDEX = (
    '<!doctype html><html><head><meta charset="utf-8" />'
    '<meta name="description" content="viejo" /><title>Viejo</title></head><body></body></html>'
)
R2 = "https://pub-abc123.r2.dev/products/ramo.webp"


def _webp(color=(200, 40, 80), size=(900, 700)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "WEBP")
    return out.getvalue()


@pytest.fixture()
def spa(app, tmp_path, monkeypatch):
    (tmp_path / "index.html").write_text(INDEX)
    (tmp_path / "equipo.html").write_text("EQUIPO")
    monkeypatch.setenv("FRONTEND_DIST_DIR", str(tmp_path))
    share.image_cache.clear()
    return app.test_client()


@pytest.fixture()
def downloads(monkeypatch):
    calls = []

    def fake(url):
        calls.append(url)
        return _webp()

    monkeypatch.setattr(share, "_download", fake)
    return calls


def _text(response) -> str:
    return response.get_data(as_text=True)


def test_ramo_existente_trae_meta(spa, make_product):
    pid = make_product(name="Ramo Café", descripcion="Rosas eternas " * 30, imageurl=R2)
    body = _text(spa.get(f"/ramo/{pid}"))
    assert "<title>Ramo Café · Dulce Eternidad</title>" in body
    assert 'property="og:title" content="Ramo Café · Dulce Eternidad"' in body
    assert "$350.00 MXN" in body and "viejo" not in body
    assert f'content="https://app.rosaseternas.test/ramo/{pid}"' in body
    assert f"https://app.rosaseternas.test/api/shop/share/ramo/{pid}.jpg" in body
    for needle in ("og:image:width", "og:locale", "twitter:card", 'rel="canonical"', "og:site_name"):
        assert needle in body
    assert body.count("<title>") == 1 and body.count('name="description"') == 1


def test_ramo_inexistente_o_inactivo_usa_meta_de_tienda(spa, make_product):
    inactivo = make_product(name="Oculto", activo=False)
    for pid in (9999, inactivo):
        response = spa.get(f"/ramo/{pid}")
        assert response.status_code == 200
        assert "<title>Dulce Eternidad · Rosas eternas hechas a mano en CDMX</title>" in _text(response)
        assert "Oculto" not in _text(response)


def test_html_del_nombre_se_escapa(spa, make_product):
    pid = make_product(name='<script>alert(1)</script>"x', descripcion="<b>hola</b>")
    body = _text(spa.get(f"/ramo/{pid}"))
    assert "<script>alert" not in body and "<b>hola" not in body
    assert "&lt;script&gt;alert(1)&lt;/script&gt;&quot;x" in body


def test_favoritos_cuenta_y_nombres(spa, make_product):
    ids = [make_product(name=f"Ramo {n}") for n in "ABCDE"]
    query = ",".join(map(str, ids)) + ",abc,-1,99999"
    body = _text(spa.get(f"/favoritos?ramos={query}"))
    assert "<title>Mis ramos favoritos · Dulce Eternidad</title>" in body
    assert "5 ramos favoritos: Ramo A, Ramo B, Ramo C y 2 más." in body
    assert "favoritos.jpg?ramos=" + ",".join(map(str, ids)) in body


def test_favoritos_maximo_12(spa, make_product):
    ids = [make_product(name=f"R{n}") for n in range(14)]
    assert len(share.parse_ids(",".join(map(str, ids)))) == 12
    assert "12 ramos favoritos" in _text(spa.get("/favoritos?ramos=" + ",".join(map(str, ids))))


def test_tienda_y_otras_rutas(spa):
    for path in ("/", "/tienda", "/lo-que-sea"):
        body = _text(spa.get(path))
        assert "<title>Dulce Eternidad · Rosas eternas hechas a mano en CDMX</title>" in body
        assert "/api/shop/share/tienda.jpg" in body and "CoDi" in body


def test_equipo_no_cambia(spa):
    assert spa.get("/equipo").data == b"EQUIPO"


def test_origen_sin_config_usa_forwarded_proto(app, spa):
    app.config["APP_ORIGIN"] = ""
    body = _text(spa.get("/tienda", headers={"X-Forwarded-Proto": "https", "Host": "dulce.example"}))
    assert 'og:url" content="https://dulce.example/tienda"' in body


def test_imagen_ramo_jpeg_1200x630(spa, make_product, downloads):
    pid = make_product(name="Ramo Café Toffee con un nombre bastante largo para envolver", imageurl=R2)
    response = spa.get(f"/api/shop/share/ramo/{pid}.jpg")
    assert response.status_code == 200
    assert response.mimetype == "image/jpeg"
    assert response.headers["Cache-Control"] == "public, max-age=86400"
    image = Image.open(io.BytesIO(response.data))
    assert image.format == "JPEG" and image.size == (1200, 630)
    assert downloads == [R2]
    spa.get(f"/api/shop/share/ramo/{pid}.jpg")
    assert downloads == [R2]  # segunda vez sale del caché


def test_imagenes_favoritos_y_tienda(spa, make_product, downloads):
    ids = [make_product(name=f"R{n}", imageurl=R2) for n in range(5)]
    for url in (
        "/api/shop/share/favoritos.jpg?ramos=" + ",".join(map(str, ids)),
        "/api/shop/share/favoritos.jpg?ramos=x,y",
        "/api/shop/share/tienda.jpg",
        "/api/shop/share/ramo/12345.jpg",
    ):
        response = spa.get(url)
        assert response.status_code == 200, url
        assert Image.open(io.BytesIO(response.data)).size == (1200, 630)


def test_host_no_permitido_no_se_descarga(spa, make_product, downloads):
    pid = make_product(name="Ajeno", imageurl="https://evil.example.com/a.webp")
    http = make_product(name="Http", imageurl="http://pub-abc.r2.dev/a.webp")
    for product in (pid, http):
        response = spa.get(f"/api/shop/share/ramo/{product}.jpg")
        assert response.status_code == 200
        assert Image.open(io.BytesIO(response.data)).size == (1200, 630)
    assert downloads == []


def test_host_r2_publico_configurado_se_permite(app, spa, make_product, downloads):
    pid = make_product(name="Propio", imageurl="https://pub-test.r2.dev/x.webp")
    spa.get(f"/api/shop/share/ramo/{pid}.jpg")
    assert downloads == ["https://pub-test.r2.dev/x.webp"]


def test_falla_de_descarga_da_fondo_liso(spa, make_product, monkeypatch):
    monkeypatch.setattr(share, "_download", lambda url: b"no es una imagen")
    pid = make_product(name="Corrupta", imageurl=R2)
    response = spa.get(f"/api/shop/share/ramo/{pid}.jpg")
    assert response.status_code == 200 and Image.open(io.BytesIO(response.data)).size == (1200, 630)


def test_descarga_respeta_tope_de_tamano(monkeypatch):
    class Fake:
        status_code = 200
        headers = {"Content-Length": str(share.MAX_IMAGE_BYTES + 1)}

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(share.requests, "get", lambda *a, **k: Fake())
    assert share._download(R2) is None


def test_privacidad_se_sirve_como_ruta_de_la_tienda_con_su_titulo(app):
    meta = share.page_meta("privacidad", {}, "https://tienda.example")
    assert meta["title"] == share.PRIVACY_TITLE
    assert meta["url"] == "https://tienda.example/privacidad"
    assert "ARCO" in meta["description"]
