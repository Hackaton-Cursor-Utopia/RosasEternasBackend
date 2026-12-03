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

from flask import current_app, has_request_context, request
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

# Tienda pública (sin sesión): más estricta que el panel, porque cualquiera puede
# poner un número ajeno. El panel de Miguel conserva LIMIT/WINDOW.
PUBLIC_PHONE_WINDOW = timedelta(minutes=30)  # 1 push por teléfono en esta ventana
PUBLIC_DAY = timedelta(hours=24)

_LOCK_IP = 0x5049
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


def _ip_digest(ip: str) -> str:
    return hashlib.sha256(f"ip:{ip}".encode()).hexdigest()


def _is_public_request() -> bool:
    """Una petición sin sesión de Miguel (tienda y checkout públicos)."""
    if not has_request_context():
        return False
    from ..security import is_authenticated

    return not is_authenticated()


def _seconds_until(oldest, window: timedelta, now) -> int:
    return max(1, int((oldest + window - now).total_seconds()) + 1)


def _check_public(session, phone: str, digest: str, ip_digest: str | None, now) -> None:
    """Límites extra de la tienda pública: 1 por teléfono cada 30 min y topes diarios."""
    if not current_app.config["SHOP_ALLOW_PUSH"]:
        raise AppError(
            "El pago con notificación CoDi no está disponible en la tienda. Elige pago con QR.",
            code="CONFLICT",
            details={"fields": {"pay_method": "qr"}},
        )
    day = [
        r
        for r in session.execute(
            select(WebhookEvento.recibidoen, WebhookEvento.payload).where(
                WebhookEvento.tipoevento == EVENT_TYPE,
                WebhookEvento.payload["telefono"].astext == digest,
                WebhookEvento.recibidoen >= now - PUBLIC_DAY,
            )
        ).all()
    ]
    recent = [r.recibidoen for r in day if r.recibidoen >= now - PUBLIC_PHONE_WINDOW]
    if recent:
        raise too_many(
            _seconds_until(min(recent), PUBLIC_PHONE_WINDOW, now),
            "A ese celular ya se le envió una notificación hace poco. Revisa tu celular o "
            "espera 30 minutos para pedir otra; también puedes pagar con QR.",
        )
    if len(day) >= current_app.config["SHOP_PUSH_PER_PHONE_DAILY"]:
        raise too_many(
            _seconds_until(min(r.recibidoen for r in day), PUBLIC_DAY, now),
            "Se alcanzó el máximo de notificaciones por día para ese celular. Paga con QR o intenta mañana.",
        )
    if ip_digest is not None:
        from_ip = session.execute(
            select(WebhookEvento.recibidoen).where(
                WebhookEvento.tipoevento == EVENT_TYPE,
                WebhookEvento.payload["ip"].astext == ip_digest,
                WebhookEvento.recibidoen >= now - PUBLIC_DAY,
            )
        ).scalars().all()
        if len(from_ip) >= current_app.config["SHOP_PUSH_PER_IP_DAILY"]:
            raise too_many(
                _seconds_until(min(from_ip), PUBLIC_DAY, now),
                "Se alcanzó el máximo de notificaciones por día desde esta conexión. Paga con QR o intenta mañana.",
            )


def register_attempt(phone: str, order_id: int, fingerprint: str | None = None) -> int:
    """Anota el intento (o lo rechaza con 429) y devuelve su id."""
    digest = _digest(phone)
    public = _is_public_request()
    ip_digest = _ip_digest(request.remote_addr) if public and request.remote_addr else None
    with Session(db.engine) as session, session.begin():
        lock_phone(session, _LOCK_ATTEMPTS, phone)
        if ip_digest is not None:
            lock_phone(session, _LOCK_IP, ip_digest)
        now = utcnow()
        if public:
            _check_public(session, phone, digest, ip_digest, now)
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
            payload={
                "telefono": digest,
                "pedido": order_id,
                "huella": fingerprint,
                # Solo la huella de la IP (nunca la IP) y solo en la tienda pública.
                **({"ip": ip_digest} if ip_digest else {}),
            },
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
