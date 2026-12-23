"""Общие типы рыночных данных и интерфейс источника цен."""

from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from enum import Enum
from typing import Protocol, Self

EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class Timeframe(Enum):
    M1 = 1
    M5 = 5
    M15 = 15
    H1 = 60
    H4 = 240

    @property
    def delta(self) -> timedelta:
        return timedelta(minutes=self.value)

    def floor(self, moment: datetime) -> datetime:
        """Начало свечи, в которую попадает момент. Границы считаются от полуночи UTC."""
        return moment - (moment - EPOCH) % self.delta


@dataclass(frozen=True, slots=True)
class Quote:
    time: datetime  # время источника, UTC
    bid: float
    ask: float

    @property
    def spread(self) -> float:
        return self.ask - self.bid


@dataclass(frozen=True, slots=True)
class Candle:
    """Свеча по bid, как на графике MT5."""

    timeframe: Timeframe
    start: datetime
    open: float
    high: float
    low: float
    close: float

    @property
    def end(self) -> datetime:
        return self.start + self.timeframe.delta


class FeedError(Exception):
    """Сбой источника цен."""


class FeedConnectionLost(FeedError):
    """Связь потеряна, имеет смысл подключиться заново."""


class FeedRejected(FeedError):
    """Источник отказал: повторять бесполезно, нужно действие пользователя."""


class MarketFeed(Protocol):
    """Источник цен. Только чтение: торговых методов здесь нет и быть не должно."""

    async def __aenter__(self) -> Self: ...

    async def __aexit__(self, *exc: object) -> None: ...

    def quotes(self) -> AsyncIterator[Quote]:
        """Поток котировок. При обрыве связи бросает FeedConnectionLost."""
        ...

    async def history(self, timeframe: Timeframe, start: datetime, end: datetime) -> list[Candle]:
        """Закрытые свечи, целиком лежащие в [start, end], по возрастанию времени."""
        ...
