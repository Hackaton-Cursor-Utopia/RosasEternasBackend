"""Único módulo que habla con pey (D1). Fuente: Backend/codi-pey-api.md (2026-10-20).

Reglas:
- Base `PEY_API_BASE_URL`, `Authorization: Bearer`, timeout en cada llamada.
- Nunca se registra la llave, ningún header, ningún cuerpo ni datos del pagador:
  solo método, ruta, código de estado y duración.
- Los GET se reintentan (429, 5xx y errores de red). Un POST que crea un cobro
  **no** se reintenta tras un timeout, error de red o 5xx (incluido el 503):
  pey no documenta idempotencia y se podría duplicar el cobro. Solo se
  reintenta con 429, que indica que la petición no se procesó (la
  documentación recomienda esperar con backoff).
- Los montos van como número JSON exacto salido de un Decimal (nunca float).

Todo lo que pey NO documenta y este código supone está marcado con
"NO DOCUMENTADO" y vive solo en este archivo:
  1. Forma de cada elemento de los listados: se asume la del objeto de
     transacción; se acepta `id` o `transactionId`.
  2. Orden y filtros de GET /transaction/api-key: no hay filtro por fecha, se
     recorren todas las páginas (tope MAX_PAGES).
  3. `payableId` de una transacción API_CODI_QR es el IDC del QR.
  4. Formato del cuerpo de error y límites de 429: solo se usa el código.
  5. Longitud máxima de `concept` en push y límites de `metadata`: concept <= 40.
  6. Idempotencia al crear: no se asume (ver reintentos arriba).
  7. pey no devuelve el vencimiento: se calcula localmente.
  8. No hay endpoint para cancelar un QR o push: la cancelación es solo local.
  9. Reintentos y timeout de los webhooks: se responde 200 a todo lo registrado.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any
from urllib.parse import quote

import requests
from flask import current_app

logger = logging.getLogger("rosas.pey")

CONCEPT_MAX = 40
MIN_EXPIRATION_SECONDS = 360
PUSH_MAX_AMOUNT = Decimal("1000000")
NUMREF_RE = re.compile(r"^[0-9]{1,7}$")
PHONE_RE = re.compile(r"^[0-9]{10}$")
MAX_PAGES = 100  # tope de seguridad al paginar (80 por página en api-key)

QR_EVENT = "codi.qr.payment_received"
PUSH_EVENT = "codi.pn.payment_received"
PAYMENT_EVENTS = (QR_EVENT, PUSH_EVENT)

_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0)
_GET_RETRY_STATUSES = {429, 500, 502, 503, 504}
_MAX_RETRY_AFTER = 5.0


# --- Errores ------------------------------------------------------------------
class PeyError(Exception):
    """4xx -> 502 PEY_REJECTED; 429, 5xx, timeout o red -> 503 PEY_UNAVAILABLE (D12)."""

    def __init__(self, message: str, *, status: int | None = None, retriable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retriable = retriable


class PeyNotConfigured(PeyError):
    """Falta PEY_API_KEY: no se llama a pey."""


class PeyValidationError(PeyError):
    """Un dato no cumple las reglas documentadas: no se llama a pey."""


class PeyMaxAmountExceeded(PeyValidationError):
    """D13: PEY_MAX_AMOUNT rechaza el monto en código, antes de llamar a pey."""


class PeyPayloadError(ValueError):
    """Un webhook o transacción de pey no trae los campos mínimos."""


# --- Resultados ---------------------------------------------------------------
@dataclass(frozen=True)
class QrResult:
    codi_qr_id: str
    qr_string: str


@dataclass(frozen=True)
class PushResult:
    transaction_id: str
    codi_id: str | None


@dataclass(frozen=True)
class CheckResult:
    ok: bool
    status: int | None
    message: str


@dataclass(frozen=True)
class PaymentNotice:
    """Un pago recibido, normalizado desde un webhook o una transacción."""

    transaction_id: str
    amount: Decimal
    date_paid: datetime
    tracking_key: str | None = None
    num_ref: str | None = None
    metadata: dict = field(default_factory=dict)  # externalMetadata: todo llega como string
    codi_qr_id: str | None = None
    source: str = "qr"  # "qr" | "push" | "desconocido"

    @classmethod
    def from_webhook(cls, event: dict) -> "PaymentNotice":
        """Forma documentada de codi.qr.payment_received y codi.pn.payment_received."""
        if not isinstance(event, dict) or event.get("type") not in PAYMENT_EVENTS:
            raise PeyPayloadError("No es un evento de pago de CoDi.")
        metadata = _dict(event.get("metadata"))
        is_push = event["type"] == PUSH_EVENT
        return cls(
            transaction_id=_required_id(event.get("transactionId")),
            amount=_amount(event.get("amount")),
            date_paid=_unix(event.get("datePaid")),
            tracking_key=_text(metadata.get("trackingKey")),
            num_ref=_text(event.get("numRef")),
            metadata=_dict(metadata.get("externalMetadata")),
            codi_qr_id=None if is_push else _identifier(event.get("codiQrId")),
            source="push" if is_push else "qr",
        )

    @classmethod
    def from_transaction(cls, tx: dict, *, qr_id: str | None = None) -> "PaymentNotice | None":
        """Transacción de GET /transaction/...; None si no es un pago CoDi recibido.

        `qr_id` se pasa cuando la transacción sale de /transaction/codi/qr/:id.
        NO DOCUMENTADO: forma de los elementos de los listados.
        """
        if not isinstance(tx, dict):
            raise PeyPayloadError("Transacción con formato inesperado.")
        if str(tx.get("status", "")).upper() != "PAID":
            return None
        if tx.get("paymentMethod") not in (None, "CODI"):
            return None
        payable_type = tx.get("payableType")
        if payable_type not in (None, "API_CODI_QR", "API_CODI_PN"):
            return None
        metadata = _dict(tx.get("metadata"))
        codi_qr_id = qr_id
        if codi_qr_id is None and payable_type == "API_CODI_QR":
            codi_qr_id = _identifier(tx.get("payableId"))
        source = {"API_CODI_QR": "qr", "API_CODI_PN": "push"}.get(payable_type, "qr" if qr_id else "desconocido")
        return cls(
            transaction_id=_required_id(tx.get("id") or tx.get("transactionId")),
            amount=_amount(tx.get("amount")),
            date_paid=_unix(tx.get("datePaid")),
            tracking_key=_text(metadata.get("trackingKey")),
            num_ref=_text(tx.get("numRef")),
            metadata=_dict(metadata.get("externalMetadata")),
            codi_qr_id=codi_qr_id,
            source=source,
        )


def _dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _clean(text: str) -> str:
    """Quita lo que Postgres no puede guardar (byte NUL y sustitutos sueltos)."""
    return text.replace("\x00", "").encode("utf-8", "replace").decode("utf-8")


def _text(value: Any) -> str | None:
    if value is None or isinstance(value, (dict, list)):
        return None
    text = _clean(str(value)).strip()
    return text or None


def _identifier(value: Any) -> str | None:
    """Un identificador con caracteres inválidos no se "arregla": se descarta."""
    text = _text(value)
    if text is None or text != str(value).strip() or len(text) > 100:
        return None
    return text


def _required_id(value: Any) -> str:
    text = _identifier(value)
    if text is None:
        raise PeyPayloadError("Falta el identificador de la transacción o no es válido.")
    return text


def _amount(value: Any) -> Decimal:
    if value is None or isinstance(value, bool):
        raise PeyPayloadError("Falta el monto.")
    try:
        amount = Decimal(str(value))
    except InvalidOperation as exc:
        raise PeyPayloadError("Monto no numérico.") from exc
    if not amount.is_finite() or amount < 0 or amount > Decimal("9999999999.99"):
        raise PeyPayloadError("Monto fuera de rango.")
    return amount.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


def _unix(value: Any) -> datetime:
    """datePaid llega en segundos Unix; si no viene se usa la hora actual."""
    if value is None or value == "":
        return datetime.now(timezone.utc)
    try:
        seconds = float(value)
        if seconds > 100_000_000_000:  # por si llegara en milisegundos (NO DOCUMENTADO)
            seconds /= 1000
        return datetime.fromtimestamp(seconds, tz=timezone.utc)
    except (TypeError, ValueError, OverflowError, OSError) as exc:
        raise PeyPayloadError("Fecha de pago inválida.") from exc


# --- HTTP ---------------------------------------------------------------------
def _encode_body(body: dict) -> str:
    """JSON con los Decimal escritos como número exacto, sin pasar por float."""
    replacements: dict[str, str] = {}

    def default(value):
        if isinstance(value, Decimal):
            token = f"__decimal_{uuid.uuid4().hex}__"
            replacements[f'"{token}"'] = format(value, "f")
            return token
        raise TypeError(f"No se puede enviar {type(value).__name__} a pey.")

    encoded = json.dumps(body, default=default, ensure_ascii=False)
    for token, number in replacements.items():
        encoded = encoded.replace(token, number)
    return encoded


def _api_key() -> str:
    key = (current_app.config.get("PEY_API_KEY") or "").strip()
    if not key:
        raise PeyNotConfigured("La API key de pey no está configurada (PEY_API_KEY).")
    return key


def _send(method: str, path: str, *, body: dict | None = None, params: dict | None = None):
    """Una sola petición HTTP. Devuelve la respuesta de requests."""
    base_url = current_app.config["PEY_API_BASE_URL"].rstrip("/")
    session = requests.Session()
    # La llave se pone solo aquí y nunca se registra.
    session.headers["Authorization"] = f"Bearer {_api_key()}"
    session.headers["Accept"] = "application/json"
    data = None
    if body is not None:
        session.headers["Content-Type"] = "application/json"
        data = _encode_body(body).encode("utf-8")

    started = time.monotonic()
    try:
        response = session.request(
            method,
            f"{base_url}{path}",
            data=data,
            params=params,
            timeout=current_app.config.get("PEY_TIMEOUT_SECONDS", 10),
            allow_redirects=False,
        )
    finally:
        session.close()
    logger.info(
        "pey %s %s -> %s (%s ms)",
        method,
        _log_path(path),
        response.status_code,
        int((time.monotonic() - started) * 1000),
    )
    return response


def _log_path(path: str) -> str:
    """Ruta sin identificadores, para los logs."""
    for prefix in ("/transaction/codi/qr/", "/transaction/bank-account/", "/bank-account/"):
        if path.startswith(prefix):
            return prefix + ":id"
    if path.startswith("/transaction/") and path != "/transaction/api-key":
        return "/transaction/:id"
    return path


def _retry_delay(response, attempt: int) -> float:
    delay = _RETRY_DELAYS[attempt]
    if response is not None and response.status_code == 429:
        header = (getattr(response, "headers", None) or {}).get("Retry-After")
        try:
            delay = max(delay, min(float(header), _MAX_RETRY_AFTER))
        except (TypeError, ValueError):
            pass
    return delay


def _request(method: str, path: str, *, body: dict | None = None, params: dict | None = None) -> dict:
    is_get = method == "GET"
    attempt = 0
    while True:
        try:
            response = _send(method, path, body=body, params=params)
        except requests.RequestException as exc:
            # Estado desconocido: un POST jamás se repite (D7).
            kind = "timeout" if isinstance(exc, requests.Timeout) else "error de red"
            logger.warning("pey %s en %s %s", kind, method, _log_path(path))
            if is_get and attempt < len(_RETRY_DELAYS):
                time.sleep(_retry_delay(None, attempt))
                attempt += 1
                continue
            message = "pey no respondió a tiempo." if kind == "timeout" else "No se pudo contactar a pey."
            raise PeyError(message, retriable=True) from exc

        status = response.status_code
        if 200 <= status < 300:
            return _decode(response)

        retry = status in _GET_RETRY_STATUSES if is_get else status == 429
        if retry and attempt < len(_RETRY_DELAYS):
            time.sleep(_retry_delay(response, attempt))
            attempt += 1
            continue

        logger.warning("pey respondió %s en %s %s", status, method, _log_path(path))
        raise PeyError(f"pey respondió {status}.", status=status, retriable=status == 429 or status >= 500)


def _decode(response) -> dict:
    try:
        data = json.loads(response.content.decode("utf-8"), parse_float=Decimal)
    except (ValueError, UnicodeDecodeError) as exc:
        raise PeyError("pey respondió algo que no es JSON.", status=response.status_code, retriable=True) from exc
    if not isinstance(data, dict):
        raise PeyError("pey respondió con un formato inesperado.", status=response.status_code, retriable=True)
    return data


# --- Validaciones documentadas -------------------------------------------------
def max_test_amount() -> Decimal | None:
    """Tope de PEY_MAX_AMOUNT; None si está desactivado ("0")."""
    raw = (current_app.config.get("PEY_MAX_AMOUNT") or "").strip()
    if not raw:
        return None
    try:
        value = Decimal(raw)
    except InvalidOperation as exc:
        raise PeyNotConfigured("PEY_MAX_AMOUNT no es un número válido.") from exc
    if not value.is_finite() or value < 0:
        raise PeyNotConfigured("PEY_MAX_AMOUNT no es un número válido.")
    return value if value > 0 else None


def check_amount(amount: Decimal) -> None:
    if not isinstance(amount, Decimal):
        raise PeyValidationError("El monto debe ser Decimal.")
    if not amount.is_finite() or amount <= 0:
        raise PeyValidationError("El monto a cobrar debe ser mayor que cero.")
    if amount != amount.quantize(Decimal("0.01")):
        raise PeyValidationError("El monto no puede tener más de 2 decimales.")
    maximum = max_test_amount()
    if maximum is not None and amount > maximum:
        raise PeyMaxAmountExceeded(
            f"Ambiente de pruebas: el monto ${amount} supera el tope PEY_MAX_AMOUNT=${maximum}."
        )


def _check_num_ref(num_ref) -> str:
    text = str(num_ref)
    if not NUMREF_RE.match(text):
        raise PeyValidationError("numRef debe tener de 1 a 7 dígitos.")
    return text


def _concept(concept: str) -> str:
    return (concept or "").strip()[:CONCEPT_MAX]


def _metadata(metadata: dict | None) -> dict:
    # pey devuelve todos los valores como string: se envían ya como string.
    return {str(key): str(value) for key, value in (metadata or {}).items() if value is not None}


# --- Operaciones ----------------------------------------------------------------
def create_qr(
    amount: Decimal,
    concept: str,
    *,
    num_ref: int | str,
    expiration_seconds: int,
    metadata: dict | None = None,
) -> QrResult:
    """POST /codi/qr. `expiration_seconds` = 0 (sin vencimiento) o >= 360."""
    check_amount(amount)
    if expiration_seconds != 0 and expiration_seconds < MIN_EXPIRATION_SECONDS:
        raise PeyValidationError("La vigencia del QR debe ser 0 o de al menos 6 minutos.")
    body = {
        "amount": amount,
        "concept": _concept(concept),
        "expiration": int(expiration_seconds),
        "numRef": _check_num_ref(num_ref),
        "metadata": _metadata(metadata),
    }
    data = _request("POST", "/codi/qr", body=body)
    codi_qr_id, qr_string = _text(data.get("id")), data.get("qrString")
    if not codi_qr_id or len(codi_qr_id) > 100 or not isinstance(qr_string, str) or not qr_string:
        raise PeyError("pey no devolvió el identificador o la cadena del QR.", retriable=True)
    return QrResult(codi_qr_id=codi_qr_id, qr_string=qr_string)  # qrString tal cual


def create_push(
    amount: Decimal,
    concept: str,
    phone: str,
    *,
    num_ref: int | str,
    expiration_seconds: int = MIN_EXPIRATION_SECONDS,
    metadata: dict | None = None,
) -> PushResult:
    """POST /codi/pn. Envía una notificación al celular del pagador."""
    check_amount(amount)
    if amount > PUSH_MAX_AMOUNT:
        raise PeyValidationError("El cobro por notificación no puede pasar de $1,000,000.")
    if not PHONE_RE.match(phone or ""):
        raise PeyValidationError("El teléfono debe tener 10 dígitos.")
    if expiration_seconds < MIN_EXPIRATION_SECONDS:
        raise PeyValidationError("La notificación debe durar al menos 6 minutos.")
    body = {
        "amount": amount,
        "phoneNumber": phone,
        "concept": _concept(concept),
        "expiration": int(expiration_seconds),
        "numRef": _check_num_ref(num_ref),
        "metadata": _metadata(metadata),
    }
    data = _request("POST", "/codi/pn", body=body)
    transaction_id = _text(data.get("transactionId"))
    if not transaction_id or len(transaction_id) > 100:
        raise PeyError("pey no devolvió el identificador de la notificación.", retriable=True)
    return PushResult(transaction_id=transaction_id, codi_id=_text(data.get("codiId")))


def get_transaction(transaction_id: str) -> dict:
    """GET /transaction/:id."""
    return _request("GET", f"/transaction/{quote(transaction_id, safe='')}")


def _paginate(path: str) -> list[dict]:
    items: list[dict] = []
    token: str | None = None
    seen: set[str] = set()
    for _ in range(MAX_PAGES):
        page = _request("GET", path, params={"nextToken": token} if token else None)
        page_items = page.get("items")
        if not isinstance(page_items, list):
            raise PeyError("pey respondió un listado con formato inesperado.", retriable=True)
        items.extend(page_items)
        token = page.get("nextToken")
        if not token:
            return items
        if token in seen:
            break
        seen.add(token)
    # Un listado incompleto no sirve para dar cobros por vencidos.
    raise PeyError("El listado de pey no terminó de paginar.", retriable=True)


def list_transactions() -> list[dict]:
    """GET /transaction/api-key, todas las páginas."""
    return _paginate("/transaction/api-key")


def qr_transactions(codi_qr_id: str) -> list[dict]:
    """GET /transaction/codi/qr/:id, todas las páginas (:id = IDC del QR)."""
    return _paginate(f"/transaction/codi/qr/{quote(codi_qr_id, safe='')}")


def check_api_key() -> CheckResult:
    """Comprueba la llave con un solo GET /transaction/api-key. No lee los datos."""
    try:
        response = _send("GET", "/transaction/api-key")
    except PeyNotConfigured as exc:
        return CheckResult(False, None, str(exc))
    except requests.Timeout:
        return CheckResult(False, None, "Error de red: pey no respondió a tiempo.")
    except requests.RequestException as exc:
        return CheckResult(
            False, None, f"Error de red: no se pudo contactar a pey ({type(exc).__name__}). Revisa PEY_API_BASE_URL."
        )
    status = response.status_code
    if status == 200:
        return CheckResult(True, status, "OK: pey aceptó la API key.")
    messages = {
        401: "401: pey rechazó la API key. Copia de nuevo PEY_API_KEY desde el portal.",
        403: "403: la API key no tiene permiso para esta consulta.",
        429: "429: demasiadas peticiones. Espera un momento y vuelve a intentar.",
    }
    if status in messages:
        return CheckResult(False, status, messages[status])
    if status >= 500:
        return CheckResult(False, status, f"{status}: pey tiene un problema. Intenta más tarde.")
    return CheckResult(False, status, f"{status}: respuesta inesperada de pey.")
