from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta

import pytest

from goldbot.market import sessions


def utc(text: str) -> datetime:
    return datetime.fromisoformat(text).replace(tzinfo=UTC)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        ("2026-12-22 21:57", True),  # зима: закрытие 21:58 UTC
        ("2026-12-22 21:58", False),
        ("2026-12-22 22:59", False),
        ("2026-12-22 23:00", True),
        ("2026-07-15 20:57", True),  # лето: на час раньше
        ("2026-07-15 20:58", False),
        ("2026-07-15 22:00", True),
        ("2026-12-18 21:58", False),  # пятница вечером
        ("2026-12-19 12:00", False),
        ("2026-12-20 22:59", False),
        ("2026-12-20 23:00", True),  # воскресенье, открытие
    ],
)
def test_regular_hours_follow_us_daylight_saving(moment: str, expected: bool) -> None:
    assert sessions.is_open(utc(moment)) is expected


@pytest.mark.parametrize(
    ("day", "expected"),
    [  # Все значения, кроме будущих, видны в архиве тиков Exness.
        ("2025-06-19", time(13, 15)),
        ("2025-11-27", time(14, 30)),
        ("2025-12-24", time(13, 30)),
        ("2025-12-25", None),
        ("2026-01-01", None),
        ("2026-01-19", time(14, 30)),
        ("2026-02-16", time(14, 30)),
        ("2026-04-03", None),  # Страстная пятница
        ("2026-05-25", time(14, 30)),
        ("2026-06-19", time(13, 0)),
        ("2026-07-03", time(13, 0)),  # 4 июля — суббота
        ("2026-09-07", time(14, 30)),
        ("2026-11-26", time(14, 30)),
        ("2026-11-27", time(14, 45)),
        ("2026-12-23", sessions.DAY_CLOSE),
        ("2027-03-26", None),
        ("2027-07-05", time(13, 15)),  # 4 июля — воскресенье
    ],
)
def test_holidays(day: str, expected: time | None) -> None:
    assert sessions.closing_time(date.fromisoformat(day)) == expected


def test_trading_day_is_not_split_by_tashkent_midnight() -> None:
    before = utc("2026-12-22 18:30")  # 23:30 по Ташкенту
    after = utc("2026-12-22 20:00")  # 01:00 по Ташкенту
    assert sessions.trading_day(before) == sessions.trading_day(after) == date(2026, 12, 22)
    assert sessions.trading_day(utc("2026-12-22 23:00")) == date(2026, 12, 23)


def test_quiet_minutes_around_the_break() -> None:
    margin = timedelta(minutes=15)
    assert not sessions.near_break(utc("2026-12-22 21:42"), margin)
    assert sessions.near_break(utc("2026-12-22 21:43"), margin)
    assert sessions.near_break(utc("2026-12-22 23:14"), margin)
    assert not sessions.near_break(utc("2026-12-22 23:15"), margin)
    assert sessions.near_break(utc("2026-12-19 12:00"), margin)
