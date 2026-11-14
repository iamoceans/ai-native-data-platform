"""Unit tests for the CLI rendering helpers."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import Decimal

from oceanus_client.formatting import dump_json, format_bytes, jsonable, render_table


@dataclass
class Point:
    x: int
    y: str


def test_render_table_pads_cells_and_marks_missing_values() -> None:
    text = render_table(["NAME", "VALUE"], [["alpha", 1], [None, True]])
    lines = text.splitlines()
    assert len(lines) == 4
    assert lines[0].startswith("NAME")
    assert set(lines[1].replace(" ", "")) == {"-"}
    assert "alpha" in lines[2]
    assert "yes" in lines[3]
    assert "-" in lines[3]


def test_render_table_clips_long_values_and_handles_empty_rows() -> None:
    text = render_table(["COL"], [["x" * 40]], max_width=10)
    assert "x" * 7 + "..." in text
    empty = render_table(["COL"], [])
    assert len(empty.splitlines()) == 2


def test_jsonable_handles_dataclasses_dates_and_decimals() -> None:
    moment = datetime(2026, 11, 14, 6, 0, tzinfo=timezone.utc)
    payload = {
        "point": Point(1, "a"),
        "when": moment,
        "amount": Decimal("1.50"),
        "blob": b"hi",
        "nested": [Decimal("2")],
    }
    converted = jsonable(payload)
    assert converted["point"] == {"x": 1, "y": "a"}
    assert converted["when"] == "2026-11-14T06:00:00Z"
    assert converted["amount"] == "1.50"
    assert converted["blob"] == "hi"
    assert converted["nested"] == ["2"]


def test_dump_json_keeps_unicode_readable() -> None:
    text = dump_json({"名称": "收入"})
    assert "名称" in text
    assert "\\u" not in text


def test_format_bytes() -> None:
    assert format_bytes(512) == "512B"
    assert format_bytes(2048) == "2.0KiB"
    assert format_bytes(5 * 1024 * 1024) == "5.0MiB"
    assert format_bytes("n/a") == "n/a"
