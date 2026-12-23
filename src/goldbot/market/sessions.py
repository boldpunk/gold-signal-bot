"""Когда золото торгуется.

Расписание привязано к Нью-Йорку, поэтому переход США на летнее время
учитывается сам. Время закрытия измерено по архиву тиков Exness XAUUSDm
(июнь, ноябрь и декабрь 2025, большая часть 2026).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

NEW_YORK = ZoneInfo("America/New_York")

DAY_OPEN = time(18, 0)
DAY_CLOSE = time(16, 58)
_THURSDAY, _FRIDAY, _SATURDAY, _SUNDAY = 3, 4, 5, 6
_DAY = timedelta(days=1)


def trading_day(moment: datetime) -> date:
    """Торговый день: начинается в 18:00 по Нью-Йорку накануне.

    Американская сессия по Ташкенту переходит через полночь, поэтому
    календарные сутки делили бы её пополам.
    """
    local = moment.astimezone(NEW_YORK)
    return local.date() + _DAY if local.time() >= DAY_OPEN else local.date()


def closing_time(day: date) -> time | None:
    """Время закрытия торгового дня по Нью-Йорку; None — торгов нет."""
    if day.weekday() in (_SATURDAY, _SUNDAY) or day in _closed_days(day.year):
        return None
    return _early_closes(day.year).get(day, DAY_CLOSE)


def session_bounds(day: date) -> tuple[datetime, datetime] | None:
    """Открытие и закрытие торгового дня в UTC."""
    close = closing_time(day)
    if close is None:
        return None
    opened = datetime.combine(day - _DAY, DAY_OPEN, NEW_YORK)
    return opened.astimezone(UTC), datetime.combine(day, close, NEW_YORK).astimezone(UTC)


def is_open(moment: datetime) -> bool:
    bounds = session_bounds(trading_day(moment))
    return bounds is not None and bounds[0] <= moment < bounds[1]


def near_break(moment: datetime, margin: timedelta) -> bool:
    """Рынок закрыт, либо до закрытия или после открытия меньше margin."""
    bounds = session_bounds(trading_day(moment))
    return bounds is None or not bounds[0] + margin <= moment < bounds[1] - margin


def _closed_days(year: int) -> set[date]:
    return {date(year, 1, 1), _easter(year) - 2 * _DAY, date(year, 12, 25)}


def _early_closes(year: int) -> dict[date, time]:
    thanksgiving = _nth_weekday(year, 11, _THURSDAY, 4)
    usual = time(14, 30)
    closes = {
        _nth_weekday(year, 1, 0, 3): usual,  # день Мартина Лютера Кинга
        _nth_weekday(year, 2, 0, 3): usual,  # день президентов
        _nth_weekday(year, 6, 0, 1) - 7 * _DAY: usual,  # день поминовения
        _nth_weekday(year, 9, 0, 1): usual,  # день труда
        thanksgiving: usual,
        thanksgiving + _DAY: time(14, 45),
        date(year, 12, 24): time(13, 30),
    }
    for holiday in (date(year, 6, 19), date(year, 7, 4)):
        observed = _observed(holiday)
        closes[observed] = time(13, 0) if observed.weekday() == _FRIDAY else time(13, 15)
    return closes


def _observed(day: date) -> date:
    """Праздник в субботу отмечают в пятницу, в воскресенье — в понедельник."""
    return day + {_SATURDAY: -_DAY, _SUNDAY: _DAY}.get(day.weekday(), timedelta())


def _nth_weekday(year: int, month: int, weekday: int, n: int) -> date:
    first = date(year, month, 1)
    return first + timedelta(days=(weekday - first.weekday()) % 7 + 7 * (n - 1))


def _easter(year: int) -> date:
    """Западная Пасха, алгоритм Мееуса — Джонса — Батчера."""
    a, b, c = year % 19, year // 100, year % 100
    d = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    e = (32 + 2 * (b % 4) + 2 * (c // 4) - d - c % 4) % 7
    f = d + e - 7 * ((a + 11 * d + 22 * e) // 451) + 114
    return date(year, f // 31, f % 31 + 1)
