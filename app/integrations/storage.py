"""Almacenamiento de imágenes de Dulce Eternidad en Cloudflare R2.

R2 es compatible con la API de S3, así que se usa boto3.

Variables de entorno requeridas (nunca las pongas en el código ni en git):
    R2_ACCOUNT_ID         ID de la cuenta de Cloudflare
    R2_ACCESS_KEY_ID      Access Key ID del token de API de R2
    R2_SECRET_ACCESS_KEY  Secret Access Key del token de API de R2
    R2_BUCKET             Nombre del bucket (por defecto: rosas-eternas-media)
    R2_PUBLIC_URL         URL pública base del bucket, sin "/" final.
                          Ej.: https://pub-xxxx.r2.dev  o  https://media.tudominio.com
"""

from __future__ import annotations

import io
import os
import uuid
from functools import lru_cache
from typing import BinaryIO

import boto3
from botocore.config import Config
from PIL import Image, ImageOps, UnidentifiedImageError

# --- Reglas de negocio -------------------------------------------------------
ALLOWED_FORMATS = {"JPEG", "PNG", "WEBP"}  # formato real detectado por Pillow
MAX_UPLOAD_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_DIMENSION = 1200  # px, lado mayor
WEBP_QUALITY = 85
KEY_PREFIX = "products/"
CACHE_CONTROL = "public, max-age=31536000"  # 1 año; el nombre es un UUID, nunca se sobrescribe

# Protección contra "decompression bombs" (imágenes pequeñas en bytes pero enormes en píxeles)
Image.MAX_IMAGE_PIXELS = 50_000_000


class ImageValidationError(ValueError):
    """La imagen no cumple las reglas (tipo, tamaño o archivo corrupto)."""


# --- Cliente R2 --------------------------------------------------------------
def load_dotenv(path: str | None = None) -> None:
    """Carga un archivo .env simple (KEY=valor) sin pisar variables ya definidas.
    Útil en local; en producción las variables vienen del entorno del servidor.
    Si el proyecto ya usa python-dotenv, esto no estorba."""
    path = path or os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")
    if not os.path.exists(path):
        return
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def _env(name: str, default: str | None = None) -> str:
    value = os.environ.get(name, default)
    if not value:
        raise RuntimeError(f"Falta la variable de entorno {name}")
    return value


@lru_cache(maxsize=1)
def get_client():
    """Cliente S3 apuntando a R2 (endpoint por cuenta, región 'auto')."""
    config_kwargs = {
        "signature_version": "s3v4",
        "retries": {"max_attempts": 3, "mode": "standard"},
    }
    try:
        # boto3 >= 1.36 agrega checksums por defecto que R2 puede rechazar;
        # 'when_required' los desactiva salvo que la operación los exija.
        config = Config(
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            **config_kwargs,
        )
    except TypeError:  # botocore antiguo, no conoce esos parámetros
        config = Config(**config_kwargs)

    return boto3.client(
        "s3",
        endpoint_url=f"https://{_env('R2_ACCOUNT_ID')}.r2.cloudflarestorage.com",
        aws_access_key_id=_env("R2_ACCESS_KEY_ID"),
        aws_secret_access_key=_env("R2_SECRET_ACCESS_KEY"),
        region_name="auto",
        config=config,
    )


def _bucket() -> str:
    return _env("R2_BUCKET", "rosas-eternas-media")


def _public_base() -> str:
    return _env("R2_PUBLIC_URL").rstrip("/")


# --- Lectura del archivo recibido ---------------------------------------------
def _read_limited(file) -> bytes:
    """Lee bytes de lo que llegue (bytes, archivo, FastAPI UploadFile, Flask FileStorage)
    sin cargar más de MAX_UPLOAD_BYTES + 1 en memoria."""
    if isinstance(file, (bytes, bytearray)):
        data = bytes(file)
    else:
        stream: BinaryIO = getattr(file, "file", None) or getattr(file, "stream", None) or file
        if not hasattr(stream, "read"):
            raise ImageValidationError("Archivo no válido.")
        data = stream.read(MAX_UPLOAD_BYTES + 1)
    if not data:
        raise ImageValidationError("El archivo está vacío.")
    if len(data) > MAX_UPLOAD_BYTES:
        raise ImageValidationError("La imagen supera el máximo de 5 MB.")
    return data


# --- API pública ---------------------------------------------------------------
def upload_image(file) -> str:
    """Valida, optimiza y sube una imagen. Devuelve su URL pública.

    - Acepta JPG, PNG o WebP de hasta 5 MB (el tipo se verifica con el contenido
      real, no con la extensión ni con el Content-Type que manda el cliente).
    - Reduce a máximo 1200 px por lado, respetando la orientación EXIF.
    - Convierte a WebP y la guarda como products/<UUID>.webp.
    """
    public_base = _public_base()  # falla antes de subir si falta la config (evita objetos huérfanos)
    data = _read_limited(file)

    try:
        with Image.open(io.BytesIO(data)) as img:
            if img.format not in ALLOWED_FORMATS:
                raise ImageValidationError("Formato no permitido. Usa JPG, PNG o WebP.")
            img = ImageOps.exif_transpose(img)  # corrige fotos de celular giradas
            img.thumbnail((MAX_DIMENSION, MAX_DIMENSION), Image.LANCZOS)  # nunca agranda

            # WebP soporta RGB y RGBA; normaliza otros modos (P, LA, CMYK, etc.)
            has_alpha = img.mode in ("RGBA", "LA") or "transparency" in img.info
            img = img.convert("RGBA" if has_alpha else "RGB")

            out = io.BytesIO()
            img.save(out, format="WEBP", quality=WEBP_QUALITY, method=6)
    except ImageValidationError:
        raise
    except (UnidentifiedImageError, Image.DecompressionBombError, OSError) as exc:
        raise ImageValidationError("La imagen está dañada o no es válida.") from exc

    key = f"{KEY_PREFIX}{uuid.uuid4()}.webp"
    get_client().put_object(
        Bucket=_bucket(),
        Key=key,
        Body=out.getvalue(),
        ContentType="image/webp",
        CacheControl=CACHE_CONTROL,
    )
    return f"{public_base}/{key}"


def delete_image(url: str) -> bool:
    """Borra una imagen a partir de su URL pública.

    Devuelve True si borró algo que era de este bucket, False si la URL no
    pertenece a nuestras imágenes (no toca nada fuera de products/).
    """
    base = _public_base() + "/"
    if not url or not url.startswith(base):
        return False
    key = url[len(base):].split("?", 1)[0]
    if not key.startswith(KEY_PREFIX) or ".." in key:
        return False
    get_client().delete_object(Bucket=_bucket(), Key=key)  # S3/R2 no falla si no existe
    return True
