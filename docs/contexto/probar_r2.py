"""Prueba de humo contra R2 real. Úsala una vez que tengas el token.

Uso:
    export R2_ACCOUNT_ID=...
    export R2_ACCESS_KEY_ID=...
    export R2_SECRET_ACCESS_KEY=...
    export R2_BUCKET=rosas-eternas-media
    export R2_PUBLIC_URL=https://pub-xxxx.r2.dev      # solo para el paso 2
    python probar_r2.py

Paso 1: sube, lee y borra un objeto de texto con boto3 puro (valida credenciales,
        endpoint y permisos Object Read & Write).
Paso 2: genera una imagen de prueba, la sube con storage.upload_image, verifica
        sus cabeceras y la borra con delete_image.
"""

import io
import sys

from PIL import Image

import storage

storage.load_dotenv()


def paso_1_boto3_puro():
    s3 = storage.get_client()
    bucket = storage._bucket()
    key = "_test/hola.txt"

    s3.put_object(Bucket=bucket, Key=key, Body=b"hola rosas eternas", ContentType="text/plain")
    body = s3.get_object(Bucket=bucket, Key=key)["Body"].read()
    assert body == b"hola rosas eternas", "El contenido leído no coincide"
    s3.delete_object(Bucket=bucket, Key=key)
    print("✅ Paso 1: put / get / delete con boto3 OK")


def paso_2_upload_image():
    buf = io.BytesIO()
    Image.new("RGB", (3000, 2000), (200, 60, 90)).save(buf, format="JPEG")
    buf.seek(0)

    url = storage.upload_image(buf)
    print("   URL pública:", url)

    key = url.split("/", 3)[3]
    head = storage.get_client().head_object(Bucket=storage._bucket(), Key=key)
    assert head["ContentType"] == "image/webp", head["ContentType"]
    assert head["CacheControl"] == "public, max-age=31536000", head["CacheControl"]
    assert key.startswith("products/") and key.endswith(".webp")

    assert storage.delete_image(url) is True
    print("✅ Paso 2: upload_image / headers / delete_image OK")
    print("   (Abre la URL en el navegador ANTES de borrar si quieres ver la imagen:")
    print("    comenta delete_image en este script para conservarla.)")


if __name__ == "__main__":
    paso_1_boto3_puro()
    if "--solo-paso-1" in sys.argv:
        sys.exit(0)
    paso_2_upload_image()
