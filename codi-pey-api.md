---
name: codi-pey-api
description: Usar al integrar, depurar o consultar la API de pey para cobros CoDi (QR, push, links de pago, transacciones, cuentas bancarias y webhooks).
---

# API CoDi de pey

Fuente: documentación de pey entregada por el equipo (versión indicada: 2026-10-20).
Docs oficiales: https://docs.pey.mx · Portal: https://portal.pey.mx · Contacto: Ramón Orraca (ramon@pey.mx)

## Reglas al usar esta skill

1. **No hay sandbox.** Toda llamada va a producción (`https://api.pey.mx`). Para probar, usa montos pequeños como `0.01` MXN.
2. **Pide confirmación antes de ejecutar** llamadas que creen cobros, envíen una notificación push a un teléfono o registren o modifiquen datos reales.
3. **La API key y el secreto del webhook** van en variables de entorno (`PEY_API_KEY`, `PEY_WEBHOOK_SECRET`) o en un gestor de secretos. Nunca en el frontend, el repositorio, los logs ni este archivo. El frontend llama al backend propio y el backend llama a pey.
4. **No inventes** endpoints ni campos. Si algo no aparece aquí, consulta la documentación oficial o dilo (ver "No documentado").
5. Las secciones marcadas como **Recomendación** son buenas prácticas añadidas, no requisitos de pey.

## Autenticación

URL base: `https://api.pey.mx`

```
Authorization: Bearer <PEY_API_KEY>
Content-Type: application/json
Accept: application/json
```

## Configuración inicial

1. Crear un perfil en https://portal.pey.mx (omitir si ya existe).
2. En **Finanzas** (https://portal.pey.mx/finance), crear una cuenta de pago:

| Tipo | Uso |
|---|---|
| `codi` | Solo cuentas bancarias mexicanas. Se captura la cuenta directamente. Recibe pagos CoDi. |
| `stripe` | Integración con Stripe. Tarjetas, Apple Pay y Google Pay. |

3. En **Desarrollador** (https://portal.pey.mx/developers), "Crear API Key", asignar nombre y vincular una cuenta de pago. Cada key admite una cuenta `codi` y una `stripe` a la vez; requiere al menos una. Para QR CoDi se necesita la `codi`.

Registrar una cuenta bancaria ante Banxico tarda **hasta 5 días hábiles**.

### Cuenta de pruebas (activa de inmediato)

- CLABE: `012180015826225713`
- Nombre: `Ramón Orraca Lascurain`

> **ADVERTENCIA:** es la cuenta de un tercero y **los pagos enviados a ella no se devuelven**. Usarla solo para pruebas con montos como `0.01` MXN. Antes de vender de verdad, cambiar a la cuenta propia del negocio y verificar que esté activa (revisar la cuenta vinculada a la API key y cualquier `bankAccountId` configurado).

## Resumen de endpoints

| Acción | Método y ruta | Éxito | Errores |
|---|---|---|---|
| Crear QR CoDi | `POST /codi/qr` | 201 | 400, 429, 500, 503 |
| Crear push CoDi | `POST /codi/pn` | 200 | 400, 429, 500, 503 |
| Registrar cuenta bancaria | `POST /bank-account` | 200 | 400, 429, 500, 503 |
| Consultar cuenta bancaria | `GET /bank-account/:id` | 200 | 400, 404, 429, 500, 503 |
| Crear link de pago | `POST /payment-link/create` | 200 | 400, 429, 500 |
| Actualizar monto de link | `POST /payment-link/update` | 200 | 400, 403, 404, 409, 429, 500 |
| Consultar link de pago | `GET /payment-link/:id` | 200 | 400, 403, 404, 429, 500 |
| Consultar transacción | `GET /transaction/:id` | 200 | 400, 404, 429, 500 |
| Transacciones de la API key | `GET /transaction/api-key` | 200 | 400, 429, 500 |
| Transacciones de cuenta bancaria | `GET /transaction/bank-account/:id` | 200 | 400, 404, 429, 500, 503 |
| Transacciones de un QR | `GET /transaction/codi/qr/:id` | 200 | 400, 404, 429, 500 |

Cada API key solo ve sus propios recursos.

## Crear QR CoDi: `POST /codi/qr`

| Campo | Tipo | Obligatorio | Reglas |
|---|---|---|---|
| `amount` | number | Sí | MXN, `>= 0`. Con `0` el pagador escribe el monto. |
| `concept` | string | No | Máximo 40 caracteres. Se muestra al pagador. |
| `expiration` | integer | No | **Segundos** de vigencia. `0` (default) = no expira. Si no es 0, mínimo `360`. |
| `numRef` | string | No | `^[0-9]{1,7}$`. Default `"0"`. |
| `generateImage` | boolean | No | Default `false`. Si es `true`, devuelve `qrImage` (PNG en base64). Puede ser más lento. |
| `bankAccountId` | string | No | ULID de una cuenta registrada por API con `codiStatus: ACTIVE`. Si se omite, cobra a la cuenta CoDi de la API key. |
| `metadata` | object | No | Datos propios; regresan en `metadata.externalMetadata`. |

Respuesta:

```json
{ "id": "35f8361d2b", "qrString": "{\"TYP\":20, ...}", "qrImage": null }
```

- `id`: IDC asignado por Banxico. Guardarlo ligado al pedido.
- `qrString`: contenido a codificar en el QR, **tal cual**, sin parsear ni reformatear.
- `qrImage`: solo presente con `generateImage: true`; puede ser `null` si falló la imagen aunque el QR sí se creó.

> **Importante:** un QR **se puede pagar más de una vez** mientras no expire, tenga o no monto fijo. Cada pago genera un evento con un `transactionId` distinto.

## Crear notificación push CoDi: `POST /codi/pn`

| Campo | Tipo | Obligatorio | Reglas |
|---|---|---|---|
| `amount` | number | Sí | `> 0` y `<= 1000000`. |
| `phoneNumber` | string | Sí | `^[0-9]{10}$` (10 dígitos, sin +52 ni espacios). |
| `concept` | string | No | Se muestra al pagador. |
| `expiration` | integer | No | Segundos. Default `360`, mínimo `360`. Aquí no se admite `0`. |
| `numRef` | string | No | `^[0-9]{1,7}$`. Default `"0"`. |
| `bankAccountId` | string | No | Igual que en el QR. |
| `metadata` | object | No | Datos propios. |

Respuesta: `transactionId` (ULID, para consultar el estado) y `codiId` (folio de Banxico, 20 dígitos).

## Cuentas bancarias

### Registrar: `POST /bank-account`

| Campo | Obligatorio | Reglas |
|---|---|---|
| `alias` | Sí | No vacío, máximo 255. |
| `name` | Sí | Nombre legal completo del titular, no vacío, máximo 255. |
| `clabe` | Sí | `^[0-9]{18}$`, dígito verificador válido y banco con CoDi. |
| `entity` | Sí | `BUSINESS` o `PERSON`. |
| `taxId` | No | RFC: 12 caracteres (moral) o 13 (física). |

Respuesta: solo `id` y `codiStatus`.

### Consultar: `GET /bank-account/:id`

Devuelve `id`, `alias`, `name`, `clabe`, `entity`, `taxId` (si se envió), `codiStatus`, `errorMessage` (solo en `ERROR`) y `dateCreated` (Unix, segundos).

| `codiStatus` | Significado |
|---|---|
| `PENDING` | Recibida, aún no se envía a Banxico. |
| `PROCESSING` | Registro en proceso. |
| `ACTIVE` | Puede recibir pagos. |
| `ERROR` | Falló; ver `errorMessage`. |

Solo la transición a `ACTIVE` dispara webhook. Los demás estados se consultan con GET.

## Links de pago

### Crear: `POST /payment-link/create`

| Campo | Obligatorio | Reglas |
|---|---|---|
| `amount` | Sí | MXN, `> 0`. |
| `successUrl` | Sí | HTTPS. Destino tras pagar. |
| `backUrl` | Sí | HTTPS. Destino si cancela o regresa. |
| `hasTip` | No | Default `false`. |
| `clientReferenceId` | No | Máximo 255 caracteres. |
| `metadata` | No | Objeto. |
| `isMultiplePayments` | No | Default `false`. Permite pagos parciales. |

Respuesta: `id` (ULID) y `url`.

### Actualizar: `POST /payment-link/update`

Body: `paymentLinkId` y `amount` (`> 0`), ambos obligatorios. Solo cambia el monto y solo si el link está en `PENDING`. Más de 2 decimales se redondean a 2 (mitad hacia arriba). Respuesta: `id`, `amount`.

### Consultar: `GET /payment-link/:id`

Devuelve `id`, `amount`, `status`, `successUrl`, `backUrl`, `hasTip`, `paymentMethods`, `dateCreated`, `clientReferenceId`, `metadata`, `isMultiplePayments`, `remainingAmount`, `transactionCount`, `transactions`.

`status`: `PENDING` | `PROCESSING` | `PAID` | `PARTIAL`.

## Transacciones

> Un QR CoDi **no** es una transacción. Su `id` (IDC) se consulta en `/transaction/codi/qr/:id`, no en `/transaction/:id`.

### `GET /transaction/:id`

| Campo | Notas |
|---|---|
| `id`, `amount`, `currency` | `currency` en ISO 4217. |
| `status` | `PENDING` o `PAID`. |
| `amountBreakdown` | `base`, `tip`, `fee`. |
| `paymentMethod` | `CARD` o `CODI`. |
| `payableType` | `PAYMENT_LINK`, `API_CODI_QR`, `API_CODI_PN`. |
| `payableId`, `description`, `applicationFee` | Si existen. |
| `dateCreated`, `datePaid` | Unix. `datePaid` solo si ya se pagó. |
| `metadata` | Ver "Metadata". |

### Listados

Todos responden `{ "items": [...], "nextToken": string | null }`. Para la siguiente página enviar `?nextToken=...` (codificado como parámetro de URL) hasta que sea `null`.

| Ruta | Por página | Notas |
|---|---|---|
| `/transaction/api-key` | 80 | Todas las de la API key (se identifica por el header). |
| `/transaction/bank-account/:id` | 80 | Pagadas, de la más reciente a la más antigua; QR y push creados con ese `bankAccountId`. |
| `/transaction/codi/qr/:id` | 20 | Las de un QR (`:id` = IDC). |

## Tipos compartidos

**Objeto de transacción** (forma resumida en links de pago y su webhook): `transactionId`, `paymentMethod`, `datePaid`, `amount` (incluye propina y comisión), `amountBreakdown` (`base`, `tip`, `fee`), `applicationFee` (number o null, comisión de pey), `metadata`.

**Metadata:**

| Campo | Notas |
|---|---|
| `clabe` | CLABE del **pagador** (solo CoDi). |
| `bankCode` | Clave Banxico del banco del pagador (solo CoDi). |
| `accountType` | Tipo de cuenta del pagador (solo CoDi). |
| `description` | Descripción (solo CoDi). |
| `trackingKey` | Clave de rastreo de Banxico (solo CoDi). |
| `externalMetadata` | Lo que se envió en `metadata` al crear el recurso por API. **Todos los valores regresan como string** (`"12345"`, `"false"`, `"null"`). |

## Webhooks

- Se configuran en Desarrollador, icono de engrane de la API key: poner la URL, "Crear Webhook" y guardar el secreto (`whsec_...`). El secreto se puede rotar ahí mismo.
- **Una API key = un solo webhook.** Un mismo endpoint debe distinguir los eventos por `type`.
- Firmados con [Standard Webhooks](https://www.standardwebhooks.com/). Usar los [SDKs oficiales](https://github.com/standard-webhooks/standard-webhooks).
- Verificar sobre el **cuerpo crudo** (string), no sobre el JSON ya parseado.
- El header `webhook-id` es la clave de idempotencia.
- Historial de entregas: engrane de la API key, "Webhook Logs".

### Eventos

| `type` | Campos además de `type` |
|---|---|
| `codi.qr.payment_received` | `amount`, `apiKeyId`, `bankAccountId`*, `codiQrId`, `concept`, `datePaid`, `metadata`, `numRef`, `transactionId` |
| `codi.pn.payment_received` | `amount`, `apiKeyId`, `bankAccountId`*, `concept`, `datePaid`, `metadata`, `numRef`, `transactionId` |
| `payment_link.status_updated` | `apiKeyId`, `paymentLinkId`, `status` (`PROCESSING`, `PARTIAL`, `PAID`), `clientReferenceId`, `remainingAmount`, `transactions[]` |
| `bank.account.updated` | `bankAccountId`, `name`, `ownerType` (`API_KEY` si se registró por API), `ownerId`, `taxId`, `codiStatus` (siempre `ACTIVE`), `clabe`, `entity` |

\* `bankAccountId` solo viene si se envió al crear el QR o la push. `bank.account.updated` no incluye `alias`, `errorMessage` ni `dateCreated`.

Ejemplo (`codi.qr.payment_received`):

```json
{
  "type": "codi.qr.payment_received",
  "amount": 150,
  "apiKeyId": "01M3QMMR6X9CBVDY1SF3G8QWNW",
  "codiQrId": "35a13c183a",
  "concept": "(dev) Order 345",
  "datePaid": 1790724818,
  "numRef": "34567",
  "transactionId": "01M3QR8H0RH0XBCKYYD242YXNV",
  "metadata": {
    "trackingKey": "0192191042",
    "externalMetadata": { "orderId": "12345" }
  }
}
```

## Código base (Python)

Dependencias: `pip install requests "qrcode[pil]" standardwebhooks flask`

### Cliente

```python
# pey_client.py
import os
import requests

BASE_URL = "https://api.pey.mx"


def pey(method: str, path: str, **kwargs) -> dict:
    headers = {
        "Authorization": f"Bearer {os.environ['PEY_API_KEY']}",
        "Accept": "application/json",
    }
    response = requests.request(method, BASE_URL + path, headers=headers, timeout=30, **kwargs)
    response.raise_for_status()  # acepta 200 y 201
    return response.json()


def create_qr(amount: float, concept: str, num_ref: str, order_id: str, expiration: int = 900) -> dict:
    return pey("POST", "/codi/qr", json={
        "amount": amount,
        "concept": concept[:40],
        "numRef": num_ref,
        "expiration": expiration,
        "metadata": {"orderId": order_id},
    })


def qr_transactions(qr_id: str) -> list:
    items, token = [], None
    while True:
        params = {"nextToken": token} if token else None
        page = pey("GET", f"/transaction/codi/qr/{qr_id}", params=params)
        items.extend(page["items"])
        token = page.get("nextToken")
        if not token:
            return items
```

### Imagen del QR

```python
# qr_image.py
import qrcode


def save_qr(qr_string: str, path: str = "codi-qr.png") -> None:
    qr = qrcode.QRCode(version=None, error_correction=qrcode.constants.ERROR_CORRECT_M,
                       box_size=10, border=4)
    qr.add_data(qr_string)
    qr.make(fit=True)
    qr.make_image(fill_color="black", back_color="white").save(path)
```

### Webhook (Flask)

```python
# webhook.py
import json
import os
from flask import Flask, request
from standardwebhooks.webhooks import Webhook

app = Flask(__name__)


def process_event(webhook_id: str, event: dict) -> None:
    """Implementar: guardar de forma atómica e idempotente (ver recomendaciones)."""
    raise NotImplementedError


@app.post("/webhooks/pey")
def pey_webhook():
    raw_body = request.get_data(as_text=True)
    headers = {k.lower(): v for k, v in request.headers.items()}
    try:
        Webhook(os.environ["PEY_WEBHOOK_SECRET"]).verify(raw_body, headers)
    except Exception:
        return {"message": "firma inválida"}, 400
    process_event(headers["webhook-id"], json.loads(raw_body))
    return {"ok": True}, 200
```

El ejemplo oficial usa AWS Lambda y responde 500 si falla la verificación; aquí se usa 400. `process_event` debe implementarse antes de usarlo: mientras tanto responde error, para no confirmar eventos que no se guardaron.

## Recomendación: flujo de venta

1. El backend calcula el total (nunca confiar en el monto que manda el frontend) y guarda el pedido como pendiente.
2. Crea el QR con monto fijo, `expiration >= 360`, `numRef` numérico del pedido y `metadata.orderId`.
3. Guarda `id` (IDC) ligado al pedido y muestra el QR.
4. Marca el pago **solo** con un webhook verificado (o consultando las transacciones del QR y encontrando una `PAID`). Crear o mostrar el QR no significa que se pagó, y `successUrl` por sí sola tampoco debe usarse como comprobante.
5. Deduplica por `webhook-id` y pon restricción única en `transactionId`.
6. Relaciona por `codiQrId` en QR, `transactionId` en push y `paymentLinkId` en links.
7. Valida el monto recibido contra el saldo. Como un QR admite varios pagos, registra cada uno (sirve para anticipos) y marca sobrepagos para revisión.
8. Si un webhook no llega, concilia con los endpoints de consulta y revisa "Webhook Logs".
9. Trata teléfonos, CLABE y nombres como datos sensibles; no los escribas completos en logs.
10. No reintentes a ciegas un `POST` tras un timeout o 5xx: la documentación no describe idempotencia al crear y podrías duplicar el QR, link o push. Con 429, espera con backoff.

## No documentado (confirmar con pey antes de depender de ello)

- Formato del cuerpo de los errores y límites exactos de peticiones (429).
- Política de reintentos y tiempo límite de los webhooks.
- Cancelación o invalidación de un QR, push o link; reembolsos.
- Esquema detallado de cada elemento en los listados de transacciones.
- Longitud máxima de `concept` en push y límites de `metadata`.
- Idempotencia en las peticiones de creación.
- Entorno de pruebas dedicado (anunciado como próximo).
