from __future__ import annotations

from datetime import UTC, datetime, timedelta

from goldbot.market.candles import CandleBuilder, CandleStore
from goldbot.market.types import Candle, Quote, Timeframe

T0 = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
GRACE = timedelta(milliseconds=300)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def quote(seconds: float, bid: float) -> Quote:
    return Quote(at(seconds), bid, bid + 0.2)


def builder(connected: float = 0) -> CandleBuilder:
    made = CandleBuilder(GRACE)
    made.connected(at(connected))
    return made


def test_boundaries_match_the_broker() -> None:
    moment = datetime(2026, 12, 22, 19, 47, 31, tzinfo=UTC)
    starts = {tf.name: tf.floor(moment).strftime("%H:%M") for tf in Timeframe}
    assert starts == {"M1": "19:47", "M5": "19:45", "M15": "19:45", "H1": "19:00", "H4": "16:00"}


def test_candle_is_built_from_bid() -> None:
    b = builder()
    for seconds, price in [(0, 10), (10, 12), (20, 9), (59.9, 11)]:
        b.add(quote(seconds, price))
    (item,) = b.close_due(at(60.3))
    assert item.complete
    assert item.candle == Candle(Timeframe.M1, T0, 10, 12, 9, 11)


def test_closes_by_time_without_next_tick_and_not_before_grace() -> None:
    b = builder()
    b.add(quote(5, 10))
    assert b.close_due(at(60.2)) == []
    assert len(b.close_due(at(60.3))) == 1
    assert b.close_due(at(61)) == []


def test_late_tick_within_grace_goes_to_its_own_candle() -> None:
    b = builder()
    b.add(quote(59, 10))
    b.add(quote(60.1, 20))  # уже следующая минута
    b.add(quote(59.95, 11))  # опоздал
    (item,) = b.close_due(at(60.3))
    assert item.candle.close == 11
    assert item.candle.high == 11


def test_tick_after_close_never_changes_a_closed_candle() -> None:
    b = builder()
    b.add(quote(30, 10))
    b.close_due(at(60.3))
    b.add(quote(59.9, 99))
    assert b.late_quotes == 1
    closed = b.close_due(at(300.3))
    assert [c.candle.timeframe for c in closed] == [Timeframe.M5]
    assert closed[0].candle.high == 99  # M5 ещё была открыта


def test_candle_started_before_connection_is_incomplete() -> None:
    b = builder(connected=90)
    b.add(quote(90, 10))
    b.add(quote(130, 10))
    flags = [item.complete for item in b.close_due(at(180.3))]
    assert flags == [False, True]


def test_all_timeframes_close_together() -> None:
    b = builder()
    b.add(quote(3590, 10))
    names = [c.candle.timeframe.name for c in b.close_due(at(3600.3))]
    assert names == ["M1", "M5", "M15", "H1"]


def test_next_close_waits_for_grace() -> None:
    b = builder()
    assert b.next_close(at(10)) == at(60.3)
    assert b.next_close(at(60.1)) == at(60.3)
    assert b.next_close(at(60.3)) == at(120.3)


def test_store_replaces_sorts_and_limits() -> None:
    def candle(minute: int, close: float) -> Candle:
        return Candle(Timeframe.M1, at(minute * 60), 1, 1, 1, close)

    store = CandleStore(limit=3)
    store.merge([candle(2, 1), candle(0, 1), candle(1, 1)])
    store.merge([candle(1, 7), candle(3, 1)])
    kept = store.get(Timeframe.M1)
    assert [c.start for c in kept] == [at(60), at(120), at(180)]
    assert kept[0].close == 7
    assert store.last_start(Timeframe.M1) == at(180)
    assert store.last_start(Timeframe.H4) is None
