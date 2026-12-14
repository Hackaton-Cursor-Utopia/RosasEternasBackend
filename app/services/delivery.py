"""Horarios de entrega (un pedido por bloque) y código de entrega.

Bloques: horas locales de CDMX, definidas por configuración (DELIVERY_SLOTS). Cada
bloque admite UN solo pedido, sea a domicilio o para recoger.

Un bloque está ocupado si algún pedido tiene `fechaentregaprogramada` dentro de
[inicio, fin), no está cancelado y no es un pedido de la tienda sin pagar con más de
DELIVERY_HOLD_MINUTES de creado (ese pedido aparta el horario mientras se paga).

Carreras: dos pedidos que piden el mismo bloque a la vez se serializan con un
`pg_advisory_xact_lock` que se toma justo antes de revisar y se suelta al confirmar
(commit/rollback) la transacción de la venta. No hace falta migración ni índice único.

Código de entrega: 4 dígitos derivados con HMAC-SHA256(SECRET_KEY, "entrega:<ridpedido>");
no se guarda. El cliente lo ve en su página de estado y Miguel se lo pide al entregar.
"""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from flask import current_app
from sqlalchemy import and_, func, not_, select

from ..errors import AppError
from ..extensions import db
from ..models import Pedido
from ..timeutil import LOCAL_TZ, to_local, utcnow

_LOCK_SLOTS = (0x5344, 1)  # pg_advisory_xact_lock(int, int)

SLOT_TAKEN_MESSAGE = "Ese horario ya no está disponible. Elige otro."
SLOT_REQUIRED_MESSAGE = "Elige la fecha y el horario de entrega."


@dataclass(frozen=True)
class Block:
    start: datetime  # aware, hora de CDMX
    end: datetime

    @property
    def label(self) -> str:
        return f"{self.start:%H:%M} – {self.end:%H:%M}"


def _parse_slots(raw: str) -> list[tuple[time, time]]:
    slots = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        begin, _, finish = part.partition("-")
        slots.append((time.fromisoformat(begin.strip()), time.fromisoformat(finish.strip())))
    return sorted(slots)


def _slot_times() -> list[tuple[time, time]]:
    return _parse_slots(current_app.config["DELIVERY_SLOTS"])


def _weekdays() -> set[int]:
    raw = str(current_app.config["DELIVERY_WEEKDAYS"])
    return {int(p) for p in raw.split(",") if p.strip()}


def blocks_for(day: date) -> list[Block]:
    """Bloques de un día (vacío si ese día de la semana está cerrado)."""
    if day.weekday() not in _weekdays():
        return []
    return [
        Block(datetime.combine(day, begin, tzinfo=LOCAL_TZ), datetime.combine(day, finish, tzinfo=LOCAL_TZ))
        for begin, finish in _slot_times()
    ]


def local_today(now: datetime | None = None) -> date:
    return to_local(now or utcnow()).date()


def first_allowed_date(*, made_to_order: bool, now: datetime | None = None) -> date:
    today = local_today(now)
    if made_to_order:
        return today + timedelta(days=int(current_app.config["DELIVERY_MADE_TO_ORDER_DAYS"]))
    return today


def _lead_ok(block: Block, *, made_to_order: bool, now: datetime) -> bool:
    if made_to_order:
        return block.start.date() >= first_allowed_date(made_to_order=True, now=now)
    return block.start >= now + timedelta(hours=int(current_app.config["DELIVERY_MIN_HOURS"]))


def _occupying(start: datetime, end: datetime, now: datetime):
    """Condiciones SQL de un pedido que ocupa un horario dentro de [start, end)."""
    from .sales import unpaid_shop_order

    expired_hold = and_(
        unpaid_shop_order(),
        Pedido.fechapedido < now - timedelta(minutes=int(current_app.config["DELIVERY_HOLD_MINUTES"])),
    )
    return (
        Pedido.fechaentregaprogramada >= start,
        Pedido.fechaentregaprogramada < end,
        Pedido.estadopedido != "Cancelado",
        not_(expired_hold),
    )


def _taken_instants(start: datetime, end: datetime, now: datetime) -> list[datetime]:
    return list(db.session.scalars(select(Pedido.fechaentregaprogramada).where(*_occupying(start, end, now))))


def is_taken(block: Block, now: datetime | None = None) -> bool:
    now = now or utcnow()
    return db.session.scalar(
        select(func.count()).select_from(Pedido).where(*_occupying(block.start, block.end, now))
    ) > 0


def list_days(*, days: int, made_to_order: bool, now: datetime | None = None) -> list[dict]:
    """Calendario público: nunca dice quién apartó un bloque."""
    now = now or utcnow()
    first = local_today(now)
    last = first + timedelta(days=days)
    minimum = first_allowed_date(made_to_order=made_to_order, now=now)
    taken = _taken_instants(
        datetime.combine(first, time.min, tzinfo=LOCAL_TZ),
        datetime.combine(last, time.min, tzinfo=LOCAL_TZ),
        now,
    )
    result = []
    for offset in range(days):
        day = first + timedelta(days=offset)
        if day < minimum:
            continue
        blocks = blocks_for(day)
        if not blocks:
            continue
        slots = []
        for block in blocks:
            busy = any(block.start <= instant < block.end for instant in taken)
            slots.append(
                {
                    "start": block.start.isoformat(),
                    "end": block.end.isoformat(),
                    "label": block.label,
                    "available": not busy and _lead_ok(block, made_to_order=made_to_order, now=now),
                }
            )
        result.append({"date": day.isoformat(), "slots": slots})
    return result


def _find_block(scheduled_at: datetime) -> Block | None:
    local = scheduled_at.astimezone(LOCAL_TZ)
    for block in blocks_for(local.date()):
        if block.start == local:  # compara instantes
            return block
    return None


def check_slot(scheduled_at: datetime | None, *, shop: bool, made_to_order: bool = False) -> Block | None:
    """Valida el horario elegido y lo reserva con un candado hasta el fin de la transacción.

    - Tienda (`shop=True`): obligatorio, con anticipación (existencia o bajo pedido).
    - Panel: opcional; solo exige un bloque válido en el futuro (Miguel decide la anticipación).
    """
    if scheduled_at is None:
        if shop:
            raise AppError(
                SLOT_REQUIRED_MESSAGE, details={"fields": {"delivery.scheduled_at": "Requerido"}}
            )
        return None
    now = utcnow()
    block = _find_block(scheduled_at)
    if block is None:
        raise AppError(
            "Ese horario no es un bloque de entrega válido.",
            code="SLOT_INVALID",
            details={"fields": {"delivery.scheduled_at": "Elige uno de los horarios disponibles."}},
        )
    in_range = _lead_ok(block, made_to_order=made_to_order, now=now) if shop else block.start > now
    if not in_range:
        raise AppError(
            "Ese horario ya no es válido. Elige otro.",
            code="SLOT_INVALID",
            details={"fields": {"delivery.scheduled_at": "Fuera del rango permitido."}},
        )
    db.session.execute(select(func.pg_advisory_xact_lock(*_LOCK_SLOTS)))
    if is_taken(block, now):
        raise AppError(SLOT_TAKEN_MESSAGE, code="SLOT_TAKEN")
    return block


# --- Código de entrega ----------------------------------------------------------
def delivery_code(order_id: int) -> str:
    key = str(current_app.config["SECRET_KEY"]).encode("utf-8")
    digest = hmac.new(key, f"entrega:{order_id}".encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{int(digest, 16) % 10000:04d}"


def public_delivery_code(order: Pedido) -> str | None:
    """Solo se muestra al cliente cuando ya pagó algo y el pedido sigue vivo."""
    if order.montopagado > 0 and order.estadopedido != "Cancelado":
        return delivery_code(order.ridpedido)
    return None


def code_matches(order_id: int, given: str | None) -> bool:
    return bool(given) and hmac.compare_digest(delivery_code(order_id), given.strip())


__all__ = [
    "Block",
    "blocks_for",
    "check_slot",
    "code_matches",
    "delivery_code",
    "list_days",
    "public_delivery_code",
]
