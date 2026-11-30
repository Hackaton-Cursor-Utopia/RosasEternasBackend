"""Fechas: todo se guarda en UTC; lo que ve Miguel usa America/Mexico_City (D13)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

LOCAL_TZ = ZoneInfo("America/Mexico_City")

_MESES = ("ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic")


def utcnow() -> datetime:
    """datetime con zona (datetime.utcnow() está deprecado desde 3.12)."""
    return datetime.now(timezone.utc)


def iso_z(value: datetime | None) -> str | None:
    """ISO 8601 UTC con Z."""
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def to_local(value: datetime) -> datetime:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(LOCAL_TZ)


def fecha_corta(value: datetime | None) -> str:
    """"30 nov 2026" en hora local."""
    if value is None:
        return ""
    local = to_local(value)
    return f"{local.day:02d} {_MESES[local.month - 1]} {local.year}"


def local_day_start(day: date) -> datetime:
    """Inicio (00:00 local) de un día, como datetime en UTC."""
    return datetime.combine(day, time.min, tzinfo=LOCAL_TZ).astimezone(timezone.utc)


def local_day_range(day_from: date | None, day_to: date | None) -> tuple[datetime | None, datetime | None]:
    """[desde, hasta) en UTC; `day_to` es inclusivo."""
    start = local_day_start(day_from) if day_from else None
    end = local_day_start(day_to + timedelta(days=1)) if day_to else None
    return start, end
