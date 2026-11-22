"""utcnow() con tz-aware datetime (datetime.utcnow() está deprecado desde 3.12)."""

from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
