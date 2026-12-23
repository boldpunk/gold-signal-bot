"""Живые данные: связь, история, свечи, контроль качества."""

from __future__ import annotations

import asyncio
import logging
import random
from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from goldbot.config import MarketConfig
from goldbot.market import sessions
from goldbot.market.candles import CandleBuilder, CandleStore, ClosedCandle
from goldbot.market.types import (
    Candle,
    FeedConnectionLost,
    FeedError,
    FeedRejected,
    MarketFeed,
    Quote,
    Timeframe,
)

log = logging.getLogger(__name__)

# Котировки в потоке прорежены сильнее, чем при построении свечей у источника.
TOLERANCE_USD = 0.05
_VERIFY_DELAY = 3.0
_REPAIR_ATTEMPTS = 5
_MAX_BACKOFF = 60.0
_STABLE_SECONDS = 60.0


@dataclass
class Health:
    connections: int = 0
    quotes: int = 0
    verified: int = 0
    corrected: int = 0
    last_quote: Quote | None = None
    last_received: datetime | None = None
    delays_ms: deque[float] = field(default_factory=lambda: deque(maxlen=20_000))


class MarketData:
    """Держит связь с источником и отдаёт закрытые свечи.

    on_candle получает свечу и признак готовности: False означает, что ряд ещё
    неполный и сигнал по нему считать нельзя.
    """

    def __init__(
        self,
        open_feed: Callable[[], Awaitable[MarketFeed]],
        config: MarketConfig,
        on_candle: Callable[[Candle, bool], None],
        on_alert: Callable[[str], None],
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._open_feed = open_feed
        self._config = config
        self._on_candle = on_candle
        self._on_alert = on_alert
        self._clock = clock
        self._grace = timedelta(milliseconds=config.candle_close_grace_ms)
        self._builder = CandleBuilder(self._grace)
        self._missing: set[tuple[Timeframe, datetime]] = set()
        self._history_loaded = False
        self._first_quote = asyncio.Event()
        self._silent = False
        self._clock_wrong = False
        self._recent_delays: list[float] = []
        self._started = clock()
        self.store = CandleStore(limit=config.history_bars * 2)
        self.health = Health()

    @property
    def ready(self) -> bool:
        return (
            self._history_loaded
            and not self._missing
            and all(len(self.store.get(tf)) >= self._config.history_bars for tf in Timeframe)
        )

    async def run(self) -> None:
        """Работает до отмены. FeedRejected выходит наружу: повторять бесполезно."""
        async with asyncio.TaskGroup() as group:
            group.create_task(self._watchdog())
            group.create_task(self._keep_connected())

    async def _keep_connected(self) -> None:
        backoff = 1.0
        loop = asyncio.get_running_loop()
        while True:
            started = loop.time()
            try:
                async with await self._open_feed() as feed:
                    self.health.connections += 1
                    await self._session(feed)
            except FeedRejected:
                raise
            except FeedError as error:
                log.warning("%s", error)
            self._history_loaded = False
            if loop.time() - started > _STABLE_SECONDS:
                backoff = 1.0
            # Случайный разброс, чтобы не подключаться одновременно со всеми после сбоя.
            await asyncio.sleep(backoff * random.uniform(0.5, 1.0))  # noqa: S311
            backoff = min(backoff * 2, _MAX_BACKOFF)

    async def _session(self, feed: MarketFeed) -> None:
        # Поток открывается раньше загрузки истории, чтобы между ними не было дыры.
        self._builder = CandleBuilder(self._grace)
        self._missing.clear()
        self._first_quote = asyncio.Event()
        quotes = feed.quotes()
        try:
            async with asyncio.TaskGroup() as group:
                group.create_task(self._pump(quotes))
                group.create_task(self._load_history(feed))
                group.create_task(self._close_candles(feed, group))
        except* FeedRejected as rejected:
            raise _first(rejected) from None
        except* FeedError as lost:
            raise _first(lost) from None

    async def _pump(self, quotes: AsyncIterator[Quote]) -> None:
        async for quote in quotes:
            now = self._clock()
            if not self._first_quote.is_set():
                self._builder.connected(max(now, quote.time))
                self._first_quote.set()
            self._builder.add(quote)
            self.health.quotes += 1
            self.health.last_quote = quote
            self.health.last_received = now
            delay = (now - quote.time).total_seconds() * 1000
            self.health.delays_ms.append(delay)
            self._recent_delays.append(delay)
        raise FeedConnectionLost("Поток котировок закончился")

    async def _load_history(self, feed: MarketFeed) -> None:
        await self._fetch_history(feed)
        # Между первой загрузкой и первой котировкой могли закрыться свечи.
        # Пауза даёт источнику время записать последнюю из них.
        await self._first_quote.wait()
        await asyncio.sleep(_VERIFY_DELAY)
        await self._fetch_history(feed)
        self._history_loaded = True
        log.info("История загружена")

    async def _fetch_history(self, feed: MarketFeed) -> None:
        now = self._clock()
        for timeframe in Timeframe:
            # Рынок открыт около 5 суток из 7; запас нужен на праздники.
            needed = timeframe.delta * self._config.history_bars * 1.6 + timedelta(days=6)
            last = self.store.last_start(timeframe)
            start = max(now - needed, last) if last is not None else now - needed
            self.store.merge(await feed.history(timeframe, start, now))
            count = len(self.store.get(timeframe))
            if count < self._config.history_bars:
                raise FeedError(
                    f"История {timeframe.name}: {count} свечей, нужно {self._config.history_bars}"
                )

    async def _close_candles(self, feed: MarketFeed, group: asyncio.TaskGroup) -> None:
        while True:
            now = self._clock()
            await asyncio.sleep(max(0.0, (self._builder.next_close(now) - now).total_seconds()))
            closed = self._builder.close_due(self._clock())
            # Сначала пишем все таймфреймы, потом сообщаем: правила должны видеть
            # свежие M15 и H1, закрывшиеся одновременно с M5.
            whole = [item for item in closed if item.complete]
            self.store.merge(item.candle for item in whole)
            self._missing |= {
                (item.candle.timeframe, item.candle.start) for item in closed if not item.complete
            }
            for item in whole:
                self._on_candle(item.candle, self.ready)
            if closed:
                group.create_task(self._verify(feed, closed))

    async def _verify(self, feed: MarketFeed, closed: list[ClosedCandle]) -> None:
        """Сверяет собранные свечи с источником. При расхождении верим источнику."""
        for item in closed:
            ours = item.candle
            theirs = await self._source_candle(feed, ours)
            if theirs is None:
                log.warning("Источник не отдал свечу %s %s", ours.timeframe.name, ours.start)
                continue
            self.store.merge([theirs])
            if not item.complete:
                self._missing.discard((ours.timeframe, ours.start))
                continue
            self.health.verified += 1
            gap = max(
                abs(ours.open - theirs.open),
                abs(ours.high - theirs.high),
                abs(ours.low - theirs.low),
                abs(ours.close - theirs.close),
            )
            if gap > TOLERANCE_USD:
                self.health.corrected += 1
                log.warning(
                    "Свеча %s %s исправлена по источнику, разница %.3f",
                    ours.timeframe.name,
                    ours.start,
                    gap,
                )

    async def _source_candle(self, feed: MarketFeed, ours: Candle) -> Candle | None:
        for _ in range(_REPAIR_ATTEMPTS):
            await asyncio.sleep(_VERIFY_DELAY)
            found = await feed.history(ours.timeframe, ours.start, ours.end)
            if found:
                return found[0]
        return None

    async def _watchdog(self) -> None:
        while True:
            await asyncio.sleep(5)
            self.check_silence()
            self._check_clock()

    def check_silence(self) -> None:
        """Один алерт на инцидент и один при восстановлении."""
        now = self._clock()
        if sessions.near_break(now, timedelta(minutes=self._config.session_break_quiet_minutes)):
            return
        limit = timedelta(seconds=self._config.no_data_alert_seconds)
        silent = now - (self.health.last_received or self._started) > limit
        if silent and not self._silent:
            self._on_alert(
                "Нет котировок больше минуты. Сигналов не будет, пока связь не вернётся."
            )
        elif self._silent and not silent:
            self._on_alert("Котировки снова приходят.")
        self._silent = silent

    def _check_clock(self) -> None:
        """Самая быстрая доставка за период: сеть её только удлиняет, часы сдвигают."""
        if len(self._recent_delays) < 20:
            return
        fastest = min(self._recent_delays)
        self._recent_delays.clear()
        wrong = abs(fastest) > self._config.max_clock_drift_ms
        if wrong and not self._clock_wrong:
            self._on_alert(f"Часы расходятся с источником цен на {fastest / 1000:+.1f} с.")
        self._clock_wrong = wrong


def _first(group: BaseExceptionGroup[FeedError]) -> FeedError:
    error: FeedError | BaseExceptionGroup[FeedError] = group
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return error
