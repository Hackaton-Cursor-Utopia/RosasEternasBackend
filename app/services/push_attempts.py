"""Control de las notificaciones push de CoDi a un celular.

Cada intento se anota ANTES de llamar a pey, en una transacción propia que se
confirma aunque la venta se deshaga: así los intentos fallidos o sin respuesta
también cuentan. Un candado consultivo por teléfono evita que dos peticiones
simultáneas rebasen el límite. Se guardan en `webhookeventos` (bitácora de lo
hablado con pey) con la huella del teléfono, no el número.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import timedelta

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from ..errors import AppError
from ..extensions import db
from ..models import WebhookEvento
from ..timeutil import utcnow

EVENT_TYPE = "intento.push"
LIMIT = 3
WINDOW = timedelta(minutes=10)
# Espera tras un intento sin respuesta: la notificación pudo haber llegado.
UNCONFIRMED_WAIT = timedelta(seconds=60)

SENT = "Procesado"
UNCONFIRMED = "Error"

_LOCK_ATTEMPTS = 0x5055  # espacios de nombres de pg_advisory_xact_lock
LOCK_DOUBLE_SUBMIT = 0x5045


def lock_phone(session, namespace: int, phone: str) -> None:
    """Candado hasta el fin de la transacción de `session`."""
    session.execute(select(func.pg_advisory_xact_lock(namespace, func.hashtext(phone))))


def too_many(seconds: int, message: str | None = None) -> AppError:
    return AppError(
        message or "Ya se enviaron notificaciones a ese celular. Espera unos minutos antes de reintentar.",
        code="RATE_LIMITED",
        details={"retry_after_seconds": seconds},
    )


def _digest(phone: str) -> str:
    return hashlib.sha256(f"push:{phone}".encode()).hexdigest()


def register_attempt(phone: str, order_id: int, fingerprint: str | None = None) -> int:
    """Anota el intento (o lo rechaza con 429) y devuelve su id."""
    digest = _digest(phone)
    with Session(db.engine) as session, session.begin():
        lock_phone(session, _LOCK_ATTEMPTS, phone)
        now = utcnow()
        recent = session.execute(
            select(WebhookEvento.recibidoen, WebhookEvento.resultado).where(
                WebhookEvento.tipoevento == EVENT_TYPE,
                WebhookEvento.payload["telefono"].astext == digest,
                WebhookEvento.recibidoen >= now - WINDOW,
            )
        ).all()
        if len(recent) >= LIMIT:
            raise too_many(int(WINDOW.total_seconds()))
        if any(r.resultado == UNCONFIRMED and r.recibidoen >= now - UNCONFIRMED_WAIT for r in recent):
            raise too_many(
                int(UNCONFIRMED_WAIT.total_seconds()),
                "pey no confirmó la notificación anterior y pudo haber llegado. "
                "Revisa el celular y espera un minuto antes de reenviar.",
            )
        attempt = WebhookEvento(
            webhookid=f"{EVENT_TYPE}:{uuid.uuid4().hex}",
            tipoevento=EVENT_TYPE,
            payload={"telefono": digest, "pedido": order_id, "huella": fingerprint},
            recibidoen=now,
        )
        session.add(attempt)
        session.flush()
        return attempt.ridevento


def recent_sent_orders(phone: str, fingerprint: str, window: timedelta) -> list[int]:
    """Pedidos cuya notificación salió hace poco por una petición con esa huella."""
    rows = db.session.scalars(
        select(WebhookEvento.payload)
        .where(
            WebhookEvento.tipoevento == EVENT_TYPE,
            WebhookEvento.resultado == SENT,
            WebhookEvento.payload["telefono"].astext == _digest(phone),
            WebhookEvento.payload["huella"].astext == fingerprint,
            WebhookEvento.recibidoen >= utcnow() - window,
        )
        .order_by(WebhookEvento.ridevento.desc())
    ).all()
    return [payload["pedido"] for payload in rows]


def record_outcome(attempt_id: int, result: str) -> None:
    with Session(db.engine) as session, session.begin():
        session.execute(
            update(WebhookEvento)
            .where(WebhookEvento.ridevento == attempt_id)
            .values(resultado=result, procesadoen=utcnow())
        )
