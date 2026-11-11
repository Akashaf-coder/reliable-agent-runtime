"""ID 与时间工具的契约测试（规范 §5）。"""

from __future__ import annotations

import re
from datetime import UTC, datetime, timedelta, timezone

import pytest

from reliable_agent.domain.ids import ISO_UTC_SUFFIX, new_id, parse_iso, to_iso, utc_now

ID_PATTERN = re.compile(r"^[a-z]+_[0-9a-f]{32}$")


def test_new_id_format() -> None:
    value = new_id("msg")
    assert ID_PATTERN.match(value), value
    assert value.startswith("msg_")


def test_new_id_is_unique() -> None:
    assert len({new_id("evt") for _ in range(1000)}) == 1000


@pytest.mark.parametrize("prefix", ["", "with space", "bad-prefix", "中文"])
def test_new_id_rejects_bad_prefix(prefix: str) -> None:
    with pytest.raises(ValueError):
        new_id(prefix)


def test_utc_now_is_aware_utc() -> None:
    moment = utc_now()
    assert moment.tzinfo is not None
    assert moment.utcoffset() == timedelta(0)


def test_to_iso_normalizes_to_utc() -> None:
    shanghai = timezone(timedelta(hours=8))
    moment = datetime(2026, 11, 11, 14, 30, tzinfo=shanghai)
    assert to_iso(moment) == "2026-11-11T06:30:00+00:00"


def test_to_iso_rejects_naive() -> None:
    with pytest.raises(ValueError):
        to_iso(datetime(2026, 11, 11, 14, 30))  # 故意构造 naive 时间


def test_parse_iso_roundtrip() -> None:
    moment = datetime(2026, 11, 11, 6, 30, tzinfo=UTC)
    assert parse_iso(to_iso(moment)) == moment
    assert ISO_UTC_SUFFIX in to_iso(moment)


def test_parse_iso_converts_offset_to_utc() -> None:
    parsed = parse_iso("2026-11-11T14:30:00+08:00")
    assert parsed.tzinfo is UTC
    assert parsed.hour == 6


@pytest.mark.parametrize(
    "value",
    ["2026-11-11T14:30:00", "not-a-date", "", "2026-11-11"],
)
def test_parse_iso_rejects_naive_or_invalid(value: str) -> None:
    with pytest.raises(ValueError):
        parse_iso(value)
