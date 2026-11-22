"""Pruebas locales de storage.py con un cliente S3 falso (no necesita credenciales)."""

import io
import os

os.environ.update(
    R2_ACCOUNT_ID="abc123",
    R2_ACCESS_KEY_ID="x",
    R2_SECRET_ACCESS_KEY="y",
    R2_BUCKET="rosas-eternas-media",
    R2_PUBLIC_URL="https://pub-test.r2.dev/",
)

import pytest
from PIL import Image

import storage


class FakeS3:
    def __init__(self):
        self.objects, self.deleted = {}, []

    def put_object(self, **kw):
        self.objects[kw["Key"]] = kw

    def delete_object(self, **kw):
        self.deleted.append(kw["Key"])


@pytest.fixture
def s3(monkeypatch):
    fake = FakeS3()
    monkeypatch.setattr(storage, "get_client", lambda: fake)
    return fake


def make(fmt, size=(3000, 2000), mode="RGB", **kw):
    buf = io.BytesIO()
    Image.new(mode, size, "red").save(buf, format=fmt, **kw)
    buf.seek(0)
    return buf


@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "WEBP"])
def test_formatos_validos_se_convierten_a_webp_y_se_reducen(s3, fmt):
    url = storage.upload_image(make(fmt))
    assert url.startswith("https://pub-test.r2.dev/products/") and url.endswith(".webp")
    obj = next(iter(s3.objects.values()))
    assert obj["ContentType"] == "image/webp"
    assert obj["CacheControl"] == "public, max-age=31536000"
    img = Image.open(io.BytesIO(obj["Body"]))
    assert img.format == "WEBP" and max(img.size) == 1200 and img.size == (1200, 800)


def test_no_agranda_imagenes_pequenas(s3):
    storage.upload_image(make("PNG", (400, 300)))
    img = Image.open(io.BytesIO(next(iter(s3.objects.values()))["Body"]))
    assert img.size == (400, 300)


def test_png_con_transparencia_y_paleta(s3):
    storage.upload_image(make("PNG", (100, 100), mode="RGBA"))
    storage.upload_image(make("PNG", (100, 100), mode="P"))
    assert len(s3.objects) == 2


def test_rechaza_gif(s3):
    with pytest.raises(storage.ImageValidationError):
        storage.upload_image(make("GIF", (50, 50), mode="P"))
    assert not s3.objects


def test_rechaza_archivo_que_no_es_imagen_aunque_se_llame_jpg(s3):
    with pytest.raises(storage.ImageValidationError):
        storage.upload_image(io.BytesIO(b"%PDF-1.4 esto no es una imagen"))


def test_rechaza_mas_de_5mb(s3):
    with pytest.raises(storage.ImageValidationError, match="5 MB"):
        storage.upload_image(io.BytesIO(b"\0" * (5 * 1024 * 1024 + 1)))


def test_rechaza_vacio(s3):
    with pytest.raises(storage.ImageValidationError):
        storage.upload_image(io.BytesIO(b""))


def test_acepta_bytes_y_objetos_tipo_uploadfile(s3):
    raw = make("JPEG", (500, 500)).getvalue()
    storage.upload_image(raw)

    class UploadFile:  # imita FastAPI/Starlette
        file = io.BytesIO(raw)

    storage.upload_image(UploadFile())
    assert len(s3.objects) == 2


def test_delete_image(s3):
    url = storage.upload_image(make("JPEG", (200, 200)))
    assert storage.delete_image(url) is True
    assert s3.deleted == [url.split("/", 3)[3]]


@pytest.mark.parametrize(
    "url",
    ["", "https://otro-sitio.com/products/a.webp", "https://pub-test.r2.dev/otra/a.webp",
     "https://pub-test.r2.dev/products/../secreto.txt"],
)
def test_delete_image_no_toca_cosas_ajenas(s3, url):
    assert storage.delete_image(url) is False
    assert s3.deleted == []


def test_cliente_real_se_construye_con_endpoint_correcto():
    storage.get_client.cache_clear()
    c = storage.get_client()
    assert c.meta.endpoint_url == "https://abc123.r2.cloudflarestorage.com"
    assert c.meta.region_name == "auto"


def test_sin_url_publica_no_sube_nada(s3, monkeypatch):
    monkeypatch.delenv("R2_PUBLIC_URL")
    with pytest.raises(RuntimeError, match="R2_PUBLIC_URL"):
        storage.upload_image(make("JPEG", (200, 200)))
    assert not s3.objects  # no deja objetos huérfanos en el bucket
