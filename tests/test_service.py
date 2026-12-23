from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from typing import Self

import pytest
from conftest import REPO
from virtual_time import VirtualClock

from goldbot.config import load_config
from goldbot.market.service import MarketData
from goldbot.market.types import (
    Candle,
    FeedConnectionLost,
    FeedRejected,
    MarketFeed,
    Quote,
    Timeframe,
)

T0 = datetime(2026, 12, 22, 12, 0, 30, tzinfo=UTC)  # вторник, рынок открыт


def price(moment: datetime) -> float:
    """Цена зависит только от времени, поэтому свечи источника можно посчитать."""
    return 3600 + (moment.timestamp() // 10 % 97) / 10


class FakeFeed:
    def __init__(
        self,
        clock: VirtualClock,
        lives: float = 1e9,
        silent_from: float = 1e9,
        bias: float = 0,
        delay: float = 0.05,
    ) -> None:
        self.clock = clock
        self.lives = lives
        self.silent_from = silent_from
        self.bias = bias
        self.delay = delay

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(self, *exc: object) -> None:
        pass

    async def quotes(self) -> AsyncIterator[Quote]:
        begin = self.clock.loop.time()
        while True:
            await asyncio.sleep(1)
            passed = self.clock.loop.time() - begin
            if passed > self.lives:
                raise FeedConnectionLost("обрыв")
            if passed < self.silent_from:
                moment = self.clock() - timedelta(seconds=self.delay)
                yield Quote(moment, price(moment), price(moment) + 0.2)

    async def history(self, timeframe: Timeframe, start: datetime, end: datetime) -> list[Candle]:
        await asyncio.sleep(0.1)
        found = []
        moment = timeframe.floor(start)
        while moment + timeframe.delta <= min(end, self.clock()):
            if moment >= start:
                found.append(self.candle(timeframe, moment))
            moment += timeframe.delta
        return found

    def candle(self, timeframe: Timeframe, start: datetime) -> Candle:
        if timeframe not in (Timeframe.M1, Timeframe.M5):
            return Candle(timeframe, start, 1, 1, 1, 1)
        # Котировки приходят раз в секунду со сдвигом delay от целой секунды.
        first = start + timedelta(seconds=1 - self.delay)
        prices = [price(first + timedelta(seconds=n)) for n in range(timeframe.value * 60)]
        return Candle(timeframe, start, prices[0], max(prices), min(prices), prices[-1] + self.bias)


class Harness:
    def __init__(self, *feeds: Callable[[VirtualClock], MarketFeed], start: datetime = T0) -> None:
        self.clock = VirtualClock(start)
        self.feeds = list(feeds)
        self.candles: list[tuple[datetime, Candle, bool]] = []
        self.alerts: list[str] = []
        self.data = MarketData(
            self.open_feed,
            load_config(REPO).market,
            lambda candle, ready: self.candles.append((self.clock(), candle, ready)),
            self.alerts.append,
            self.clock,
        )

    async def open_feed(self) -> MarketFeed:
        make = self.feeds.pop(0) if len(self.feeds) > 1 else self.feeds[0]
        return make(self.clock)

    def run(self, seconds: float) -> None:
        async def main() -> None:
            try:
                async with asyncio.timeout(seconds):
                    await self.data.run()
            except TimeoutError:
                pass

        self.clock.run(main())

    def starts(self, timeframe: Timeframe) -> list[datetime]:
        return [c.start for c in self.data.store.get(timeframe)]


def assert_no_holes(starts: list[datetime], timeframe: Timeframe) -> None:
    steps = {b - a for a, b in zip(starts, starts[1:], strict=False)}
    assert steps == {timeframe.delta}


def test_history_and_live_candles_join_without_holes() -> None:
    h = Harness(FakeFeed)
    h.run(1200)
    for timeframe in Timeframe:
        assert_no_holes(h.starts(timeframe), timeframe)
    assert h.starts(Timeframe.M1)[-1] == h.clock().replace(second=0) - timedelta(minutes=1)
    assert h.data.ready
    assert h.data.health.verified > 15
    assert h.data.health.corrected == 0
    assert h.alerts == []


def test_candle_is_delivered_right_after_the_grace_period() -> None:
    h = Harness(FakeFeed)
    h.run(700)
    delays = [(moment - candle.end).total_seconds() for moment, candle, _ in h.candles]
    assert delays
    assert all(0.3 <= delay < 0.31 for delay in delays)


def test_partial_first_candle_is_taken_from_the_source_and_not_announced() -> None:
    h = Harness(FakeFeed)
    h.run(400)
    announced = [c.start for _, c, _ in h.candles]
    first_minute = T0.replace(second=0)
    assert first_minute not in announced
    stored = {c.start: c for c in h.data.store.get(Timeframe.M1)}
    assert stored[first_minute] == FakeFeed(h.clock).candle(Timeframe.M1, first_minute)


def test_not_ready_until_partial_candle_is_repaired() -> None:
    h = Harness(FakeFeed)
    h.run(700)
    ready = [(c.timeframe, c.start.minute, flag) for _, c, flag in h.candles]
    m5 = [flag for timeframe, _, flag in ready if timeframe is Timeframe.M5]
    assert m5 == [True]  # первая M5 неполная и не объявлена, вторая готова
    assert (Timeframe.M1, 4, False) in ready  # M5 12:00 ждёт свечу источника


def test_reconnect_fills_the_gap() -> None:
    h = Harness(lambda clock: FakeFeed(clock, lives=200), FakeFeed)
    h.run(1200)
    assert h.data.health.connections == 2
    assert_no_holes(h.starts(Timeframe.M1), Timeframe.M1)
    assert_no_holes(h.starts(Timeframe.M5), Timeframe.M5)
    assert h.data.ready


def test_source_wins_when_candles_differ() -> None:
    h = Harness(lambda clock: FakeFeed(clock, bias=0.5))
    h.run(400)
    assert h.data.health.corrected > 0
    last = h.data.store.get(Timeframe.M1)[-2]
    assert last == FakeFeed(h.clock, bias=0.5).candle(Timeframe.M1, last.start)


def test_silence_gives_one_alert_and_one_recovery() -> None:
    h = Harness(lambda clock: FakeFeed(clock, lives=400, silent_from=100), FakeFeed)
    h.run(900)
    assert [a[:13] for a in h.alerts] == ["Нет котировок", "Котировки сно"]


def test_no_alert_when_source_never_connects_during_the_break() -> None:
    def refuse(clock: VirtualClock) -> MarketFeed:
        raise FeedConnectionLost("нет сети")

    h = Harness(refuse, start=datetime(2026, 12, 19, 12, 0, tzinfo=UTC))  # суббота
    h.run(3600)
    assert h.alerts == []


def test_alert_when_source_never_connects_in_trading_hours() -> None:
    def refuse(clock: VirtualClock) -> MarketFeed:
        raise FeedConnectionLost("нет сети")

    h = Harness(refuse)
    h.run(3600)
    assert len(h.alerts) == 1


def test_wrong_clock_is_reported_once() -> None:
    h = Harness(lambda clock: FakeFeed(clock, delay=2.0))
    h.run(300)
    assert [a for a in h.alerts if "Часы расходятся" in a] == [h.alerts[0]]


def test_rejection_stops_the_service() -> None:
    def refuse(clock: VirtualClock) -> MarketFeed:
        raise FeedRejected("доступ отозван")

    h = Harness(refuse)
    with pytest.raises(ExceptionGroup) as caught:
        h.run(60)
    assert caught.group_contains(FeedRejected, match="доступ отозван")
