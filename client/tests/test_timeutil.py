"""Unit tests for timestamp parsing and display helpers."""

from __future__ import annotations

from datetime import date, datetime, timedelta

import pytest

from oceanus_client.timeutil import (
    UTC,
    age_seconds,
    humanize_age,
    iso,
    parse_when,
    short,
)


def test_iso_inputs_and_offsets_normalise_to_utc() -> None:
    assert parse_when("2026-11-14T06:00:00Z") == datetime(2026, 11, 14, 6, tzinfo=UTC)
    assert parse_when("2026-11-14T14:00:00+08:00") == datetime(2026, 11, 14, 6, tzinfo=UTC)
    assert parse_when("2026-11-14T06:00:00") == datetime(2026, 11, 14, 6, tzinfo=UTC)
    assert parse_when(datetime(2026, 11, 14, 6)) == datetime(2026, 11, 14, 6, tzinfo=UTC)


def test_date_only_and_end_of_day() -> None:
    assert parse_when("2026-11-14") == datetime(2026, 11, 14, tzinfo=UTC)
    end = parse_when("2026-11-14", end_of_day=True)
    assert end.hour == 23 and end.minute == 59 and end.second == 59
    assert end.microsecond == 999999
    assert parse_when(date(2026, 11, 14), end_of_day=True) == end


def test_epoch_and_relative_forms() -> None:
    assert parse_when(0) == datetime(1970, 1, 1, tzinfo=UTC)
    before = datetime.now(tz=UTC)
    minus = parse_when("-90m")
    plus = parse_when("+2h")
    after = datetime.now(tz=UTC)
    assert before - timedelta(minutes=90, seconds=2) <= minus <= after - timedelta(minutes=90)
    assert before + timedelta(hours=2) <= plus <= after + timedelta(hours=2)


def test_calendar_words_use_utc_days() -> None:
    today = parse_when("today")
    yesterday = parse_when("yesterday")
    assert today.tzinfo == UTC and today.hour == 0 and today.minute == 0
    assert yesterday == today - timedelta(days=1)
    assert parse_when("today", end_of_day=True).microsecond == 999999


def test_invalid_values_raise() -> None:
    with pytest.raises(ValueError):
        parse_when("")
    with pytest.raises(ValueError):
        parse_when("not-a-date")


def test_display_helpers() -> None:
    moment = datetime(2026, 11, 14, 6, 0, 0, 123456, tzinfo=UTC)
    assert iso(moment) == "2026-11-14T06:00:00.123456Z"
    assert short(moment) == "2026-11-14 06:00:00Z"
    assert short(None) == "-"
    assert age_seconds(moment, now=moment + timedelta(seconds=5)) == 5
    assert age_seconds(moment + timedelta(seconds=5), now=moment) == 0
    assert humanize_age(0) == "0s"
    assert humanize_age(65) == "1m05s"
    assert humanize_age(3661) == "1h01m"
    assert humanize_age(90061) == "1d01h"
    assert humanize_age(None) == "-"
