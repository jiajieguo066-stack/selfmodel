"""UTC timestamp helpers."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta


def utcnow() -> datetime:
    return datetime.now(UTC)


def isoformat(value: datetime | None = None) -> str:
    stamp = value or utcnow()
    if stamp.tzinfo is None:
        stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(UTC).isoformat()


def parse_iso(value: str | None) -> datetime | None:
    if not value:
        return None
    text = value.strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        for fmt in ("%Y-%m-%d", "%Y/%m/%d", "%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S"):
            try:
                parsed = datetime.strptime(text, fmt)
                break
            except ValueError:
                parsed = None
        if parsed is None:
            return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)


def utc_day(value: datetime | str | None) -> str:
    if isinstance(value, str):
        parsed = parse_iso(value) or utcnow()
    elif isinstance(value, datetime):
        parsed = value if value.tzinfo else value.replace(tzinfo=UTC)
        parsed = parsed.astimezone(UTC)
    else:
        parsed = utcnow()
    return parsed.date().isoformat()


def floor_minute(value: datetime) -> datetime:
    stamp = value if value.tzinfo else value.replace(tzinfo=UTC)
    stamp = stamp.astimezone(UTC)
    return stamp.replace(second=0, microsecond=0)


def add_minutes(value: datetime, minutes: int) -> datetime:
    return value + timedelta(minutes=minutes)
