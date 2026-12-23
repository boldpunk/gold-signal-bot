"""Сборка свечей из котировок и хранение закрытых рядов."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta

from goldbot.market.types import Candle, Quote, Timeframe


@dataclass(slots=True)
class _Bucket:
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True, slots=True)
class ClosedCandle:
    candle: Candle
    # False: часть свечи прошла без связи, верить можно только свече источника.
    complete: bool


class CandleBuilder:
    """Закрывает свечи по времени, а не по первому тику следующей."""

    def __init__(self, grace: timedelta) -> None:
        self._grace = grace
        self._buckets: dict[Timeframe, dict[datetime, _Bucket]] = {tf: {} for tf in Timeframe}
        self._closed_until: dict[Timeframe, datetime] = {}
        self._connected_at: datetime | None = None
        self.late_quotes = 0

    def connected(self, moment: datetime) -> None:
        """Связь появилась. Свечи, начатые раньше этого момента, неполные."""
        self._connected_at = moment

    def add(self, quote: Quote) -> None:
        price = quote.bid
        late = False
        for timeframe, buckets in self._buckets.items():
            start = timeframe.floor(quote.time)
            closed_until = self._closed_until.get(timeframe)
            if closed_until is not None and start < closed_until:
                late = True
                continue
            bucket = buckets.get(start)
            if bucket is None:
                buckets[start] = _Bucket(price, price, price, price)
            else:
                bucket.high = max(bucket.high, price)
                bucket.low = min(bucket.low, price)
                bucket.close = price
        self.late_quotes += late

    def close_due(self, now: datetime) -> list[ClosedCandle]:
        """Свечи, которые закончились к моменту now (с учётом ожидания опоздавших тиков)."""
        done = []
        for timeframe, buckets in self._buckets.items():
            boundary = timeframe.floor(now - self._grace)
            for start in sorted(s for s in buckets if s < boundary):
                b = buckets.pop(start)
                candle = Candle(timeframe, start, b.open, b.high, b.low, b.close)
                complete = self._connected_at is not None and self._connected_at <= start
                done.append(ClosedCandle(candle, complete))
            self._closed_until[timeframe] = max(
                boundary, self._closed_until.get(timeframe, boundary)
            )
        return done

    def next_close(self, now: datetime) -> datetime:
        """Когда в следующий раз вызвать close_due."""
        return Timeframe.M1.floor(now - self._grace) + Timeframe.M1.delta + self._grace


class CandleStore:
    """Закрытые свечи одного инструмента, по возрастанию времени."""

    def __init__(self, limit: int) -> None:
        self._limit = limit
        self._series: dict[Timeframe, dict[datetime, Candle]] = {tf: {} for tf in Timeframe}

    def merge(self, candles: Iterable[Candle]) -> None:
        """Добавляет свечи; при совпадении времени новая заменяет старую."""
        touched = set()
        for candle in candles:
            self._series[candle.timeframe][candle.start] = candle
            touched.add(candle.timeframe)
        for timeframe in touched:
            ordered = sorted(self._series[timeframe].items())
            self._series[timeframe] = dict(ordered[-self._limit :])

    def get(self, timeframe: Timeframe) -> list[Candle]:
        return list(self._series[timeframe].values())

    def last_start(self, timeframe: Timeframe) -> datetime | None:
        return next(reversed(self._series[timeframe]), None)
