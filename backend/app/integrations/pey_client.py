"""create_qr, create_push, list_transactions, PaymentNotice, PeyError (D1, D6, 4.11).

Es el único módulo que habla con pey (D1). Las pruebas lo reemplazan con un
FakePey (fixture de tests/conftest.py), igual que storage.py con FakeS3.

Todo lo marcado "A CONFIRMAR CON DOCS DE PEY" es un supuesto sin
documentación oficial (riesgos R1 y R11 del diseño): queda aislado aquí para
que, cuando se confirme el formato real, solo cambien estas funciones.
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Any

import requests
from flask import current_app

from ..money import D
from ..timeutil import utcnow

logger = logging.getLogger(__name__)

# D13/4.11: solo se reintenta 503, dos veces, con 0.5 s y luego 1 s.
_RETRY_DELAYS: tuple[float, ...] = (0.5, 1.0)


class PeyError(Exception):
    """4xx -> 502 PEY_REJECTED; 5xx/timeout -> 503 PEY_UNAVAILABLE (D12)."""

    def __init__(self, message: str, *, status: int | None = None, retriable: bool = False) -> None:
        super().__init__(message)
        self.status = status
        self.retriable = retriable


class PeyMaxAmountExceeded(PeyError):
    """D13: PEY_MAX_AMOUNT rechaza el monto en código, antes de llamar a pey."""

    def __init__(self, message: str) -> None:
        super().__init__(message, status=None, retriable=False)


@dataclass(frozen=True)
class QrResult:
    codi_qr_id: str
    qr_string: str
    expires_at: datetime | None
    raw: dict


@dataclass(frozen=True)
class PushResult:
    push_id: str | None
    expires_at: datetime | None
    raw: dict


@dataclass(frozen=True)
class PaymentNotice:
    transaction_id: str
    tracking_key: str | None
    amount: Decimal
    num_ref: str | None
    metadata: dict
    codi_qr_id: str | None
    date_paid: datetime

    @classmethod
    def from_webhook(cls, evt: dict) -> "PaymentNotice":
        # ⚠ A CONFIRMAR CON DOCS DE PEY: forma exacta de evt["data"] (4.8).
        data = evt.get("data", {})
        return cls(
            transaction_id=data["transactionId"],
            tracking_key=data.get("trackingKey"),
            amount=D(data["amount"]),
            num_ref=data.get("numRef"),
            metadata=data.get("metadata") or {},
            codi_qr_id=data.get("qrId"),  # ⚠ A CONFIRMAR: ¿viene y con qué nombre?
            date_paid=_parse_datetime(data.get("datePaid")) or utcnow(),
        )

    @classmethod
    def from_transaction(cls, tx: dict) -> "PaymentNotice":
        # ⚠ A CONFIRMAR CON DOCS DE PEY: forma exacta de GET /transaction/api-key.
        return cls(
            transaction_id=tx["transactionId"],
            tracking_key=tx.get("trackingKey"),
            amount=D(tx["amount"]),
            num_ref=tx.get("numRef"),
            metadata=tx.get("metadata") or {},
            codi_qr_id=tx.get("qrId"),
            date_paid=_parse_datetime(tx.get("datePaid")) or utcnow(),
        )


def _parse_datetime(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    return datetime.fromisoformat(str(value).replace("Z", "+00:00"))


def _check_max_amount(amount: Decimal) -> None:
    raw_max = current_app.config.get("PEY_MAX_AMOUNT")
    if not raw_max:
        return
    max_amount = D(raw_max)
    if max_amount > 0 and amount > max_amount:
        raise PeyMaxAmountExceeded(
            f"El monto ${amount} supera el tope de pruebas PEY_MAX_AMOUNT=${max_amount}."
        )


def _build_session() -> requests.Session:
    session = requests.Session()
    # Nunca loguear este header (D13): se pone una sola vez, aquí.
    session.headers["Authorization"] = f"Bearer {current_app.config['PEY_API_KEY']}"
    return session


def _request(method: str, path: str, *, json: dict | None = None, params: dict | None = None) -> dict:
    base_url = current_app.config["PEY_API_BASE_URL"].rstrip("/")
    url = f"{base_url}{path}"
    session = _build_session()

    attempt = 0
    while True:
        try:
            response = session.request(method, url, json=json, params=params, timeout=10)
        except requests.Timeout as exc:
            # D7: nunca se reintenta un POST después de un timeout (estado desconocido).
            logger.warning("pey_client timeout en %s %s", method, path)
            raise PeyError("pey no respondió a tiempo.", status=None, retriable=True) from exc
        except requests.RequestException as exc:
            logger.warning("pey_client error de red en %s %s", method, path)
            raise PeyError("No se pudo contactar a pey.", status=None, retriable=True) from exc

        if response.status_code == 503 and attempt < len(_RETRY_DELAYS):
            time.sleep(_RETRY_DELAYS[attempt])
            attempt += 1
            continue

        if 200 <= response.status_code < 300:
            return response.json() if response.content else {}

        logger.warning("pey_client respondió %s en %s %s", response.status_code, method, path)
        raise PeyError(
            f"pey respondió {response.status_code}.",
            status=response.status_code,
            retriable=response.status_code >= 500,
        )


def create_qr(
    amount: Decimal, concept: str, expiration_min: int, num_ref: int, metadata: dict
) -> QrResult:
    """POST /codi/qr."""
    _check_max_amount(amount)
    body = {
        "amount": str(amount),  # ⚠ A CONFIRMAR: ¿string o número? (4.11)
        "concept": concept,
        "expiration": expiration_min,  # ⚠ A CONFIRMAR: unidad real (¿min, seg, fecha?)
        "numRef": num_ref,
        "metadata": metadata,
    }
    data = _request("POST", "/codi/qr", json=body)
    return QrResult(
        codi_qr_id=str(data.get("qrId") or data.get("id") or ""),  # ⚠ A CONFIRMAR: nombre del campo
        qr_string=data.get("qrString", ""),
        expires_at=_parse_datetime(data.get("expiresAt")),
        raw=data,
    )


def create_push(amount: Decimal, concept: str, phone: str, num_ref: int, metadata: dict) -> PushResult:
    """POST /codi/pn."""
    _check_max_amount(amount)
    body = {
        "amount": str(amount),
        "concept": concept,
        "phone": phone,
        "numRef": num_ref,
        "metadata": metadata,
    }
    data = _request("POST", "/codi/pn", json=body)
    return PushResult(
        push_id=data.get("pushId"),  # ⚠ A CONFIRMAR: ¿qué devuelve /codi/pn?
        expires_at=_parse_datetime(data.get("expiresAt")),
        raw=data,
    )


def list_transactions(since: datetime) -> list[PaymentNotice]:
    """GET /transaction/api-key."""
    params = {"since": since.isoformat()}  # ⚠ A CONFIRMAR: filtros/paginación reales (D9)
    data = _request("GET", "/transaction/api-key", params=params)
    items = data.get("items", data) if isinstance(data, dict) else data
    return [PaymentNotice.from_transaction(tx) for tx in items or []]
