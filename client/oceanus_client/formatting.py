"""Small output helpers shared by the CLI (no third-party dependencies)."""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Iterable, List, Mapping, Sequence

from .timeutil import iso


def jsonable(value: Any) -> Any:
    if is_dataclass(value) and not isinstance(value, type):
        return jsonable(asdict(value))
    if isinstance(value, Mapping):
        return {str(key): jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [jsonable(item) for item in value]
    if isinstance(value, datetime):
        return iso(value)
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        return value.decode("utf-8", "replace")
    return value


def dump_json(value: Any, *, indent: int = 2) -> str:
    return json.dumps(jsonable(value), indent=indent, ensure_ascii=False, default=str)


def _cell(value: Any) -> str:
    if value is None:
        return "-"
    if isinstance(value, bool):
        return "yes" if value else "no"
    text = str(value)
    return text if text else "-"


def _clip(text: str, width: int) -> str:
    if len(text) <= width:
        return text
    if width <= 3:
        return text[:width]
    return text[: width - 3] + "..."


def render_table(
    headers: Sequence[str],
    rows: Iterable[Sequence[Any]],
    *,
    max_width: int = 44,
    min_width: int = 3,
) -> str:
    text_rows: List[List[str]] = [[_cell(value) for value in row] for row in rows]
    widths: List[int] = []
    for index, header in enumerate(headers):
        width = len(str(header))
        for row in text_rows:
            if index < len(row):
                width = max(width, min(len(row[index]), max_width))
        widths.append(max(min_width, width))

    def line(cells: Sequence[str]) -> str:
        parts = []
        for index, width in enumerate(widths):
            value = cells[index] if index < len(cells) else ""
            parts.append(_clip(value, width).ljust(width))
        return "  ".join(parts).rstrip()

    output = [line([str(header) for header in headers])]
    output.append("  ".join("-" * width for width in widths))
    output.extend(line(row) for row in text_rows)
    return "\n".join(output)


def format_bytes(value: Any) -> str:
    try:
        size = float(value)
    except (TypeError, ValueError):
        return str(value)
    for unit in ("B", "KiB", "MiB", "GiB"):
        if size < 1024 or unit == "GiB":
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    return f"{size:.1f}GiB"
