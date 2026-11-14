"""Timestamp parsing shared by the client and the CLI.

The platform stores UTC instants and prints them as ISO-8601 with an offset. The
client therefore accepts anything that resolves to one instant and normalises it
to UTC; naive input is read as UTC (never as the machine's local zone) because
that is what the control database compares against.
"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Union

UTC = timezone.utc

_RELATIVE = re.compile(r"^(?P<sign>[+-])(?P<count>\d+)(?P<unit>[smhdw])$")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 604800}

WhenLike = Union[str, date, datetime, int, float]


def utcnow() -> datetime:
    return datetime.now(tz=UTC)


def parse_when(value: WhenLike, *, end_of_day: bool = False) -> datetime:
    """Return an aware UTC instant for *value*.

    'end_of_day' only matters for date-only strings and dates: the bound becomes
    23:59:59.999999 UTC of that day, so 'until=2026-11-14' covers the whole 14th
    instead of silently dropping it.
    """

    if isinstance(value, datetime):
        moment = value
        date_only = False
    elif isinstance(value, date):
        moment = datetime(value.year, value.month, value.day)
        date_only = True
    elif isinstance(value, (int, float)):
        return datetime.fromtimestamp(float(value), tz=UTC)
    else:
        raw = str(value).strip()
        if not raw:
            raise ValueError("empty timestamp")
        lowered = raw.lower()
        if lowered == "now":
            return utcnow()
        if lowered == "today":
            today = utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
            return today + timedelta(days=1) - timedelta(microseconds=1) if end_of_day else today
        if lowered == "yesterday":
            day = utcnow().replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=1)
            return day + timedelta(days=1) - timedelta(microseconds=1) if end_of_day else day
        relative = _RELATIVE.match(raw)
        if relative:
            seconds = int(relative.group("count")) * _UNIT_SECONDS[relative.group("unit")]
            delta = timedelta(seconds=seconds)
            return utcnow() - delta if relative.group("sign") == "-" else utcnow() + delta
        text = raw[:-1] + "+00:00" if raw.endswith("Z") else raw
        moment = datetime.fromisoformat(text)
        date_only = len(raw) == 10

    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    if date_only and end_of_day:
        moment = moment + timedelta(days=1) - timedelta(microseconds=1)
    return moment.astimezone(UTC)


def iso(value: "datetime") -> str:
    return value.astimezone(UTC).isoformat().replace("+00:00", "Z")


def short(value: "datetime | None") -> str:
    if value is None:
        return "-"
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S") + "Z"


def age_seconds(since: "datetime", *, now: "datetime | None" = None) -> int:
    reference = now or utcnow()
    return max(0, int((reference - since.astimezone(UTC)).total_seconds()))


def humanize_age(seconds: "int | None") -> str:
    if seconds is None:
        return "-"
    seconds = int(seconds)
    if seconds < 60:
        return f"{seconds}s"
    if seconds < 3600:
        return f"{seconds // 60}m{seconds % 60:02d}s"
    if seconds < 86400:
        return f"{seconds // 3600}h{(seconds % 3600) // 60:02d}m"
    return f"{seconds // 86400}d{(seconds % 86400) // 3600:02d}h"
