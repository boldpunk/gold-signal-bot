from __future__ import annotations

import asyncio
import json
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from websockets.asyncio.server import ServerConnection, serve

from goldbot.market import ctrader
from goldbot.market.ctrader import CTraderError, CTraderFeed, Msg
from goldbot.market.types import Candle, FeedConnectionLost, FeedRejected, Timeframe

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=UTC)
DEMO = {"ctidTraderAccountId": "77", "isLive": False, "brokerTitleShort": "TestBroker"}
GOLD = {"symbolId": 41, "symbolName": "XAUUSD"}


class FakeServer:
    """Отвечает как cTrader Open API в режиме JSON."""

    def __init__(self) -> None:
        self.accounts: dict[str, Any] = {
            "permissionScope": "SCOPE_VIEW",
            "ctidTraderAccount": [DEMO],
        }
        self.symbols: list[dict[str, Any]] = [{"symbolId": 1, "symbolName": "EURUSD"}, GOLD]
        self.errors: dict[int, str] = {}
        self.spots: list[dict[str, Any]] = []
        self.after_spots: dict[str, Any] | None = None
        self.max_span = timedelta(days=3)
        self.max_bars = 10_000
        self.received: list[dict[str, Any]] = []

    async def handle(self, socket: ServerConnection) -> None:
        async for raw in socket:
            message = json.loads(raw)
            self.received.append(message)
            kind, body = message["payloadType"], message["payload"]
            if kind == Msg.HEARTBEAT:
                continue
            answer, payload = self.answer(kind, body)
            await self.send(socket, answer, payload, message["clientMsgId"])
            if kind == Msg.SPOTS_REQ:
                for spot in self.spots:
                    await self.send(socket, Msg.SPOT_EVENT, spot)
                if self.after_spots is not None:
                    await self.send(socket, **self.after_spots)
                else:
                    await socket.close()

    async def send(
        self, socket: ServerConnection, kind: int, payload: dict[str, Any], message_id: str = ""
    ) -> None:
        message = {"payloadType": kind, "payload": payload}
        if message_id:
            message["clientMsgId"] = message_id
        await socket.send(json.dumps(message))

    def answer(self, kind: int, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        if kind in self.errors:
            return Msg.ERROR, {"errorCode": self.errors[kind], "description": "подробности"}
        match kind:
            case Msg.ACCOUNTS_REQ:
                return Msg.ACCOUNTS_RES, self.accounts
            case Msg.SYMBOLS_REQ:
                return Msg.SYMBOLS_RES, {"symbol": self.symbols}
            case Msg.TRENDBARS_REQ:
                return self.trendbars(body)
            case _:
                return kind + 1, {}

    def trendbars(self, body: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        start, end = body["fromTimestamp"], body["toTimestamp"]
        if end - start > self.max_span / timedelta(milliseconds=1):
            return Msg.ERROR, {"errorCode": "INCORRECT_BOUNDARIES"}
        step = {1: 1, 5: 5, 7: 15, 9: 60, 10: 240}[body["period"]]
        first = -(-start // 60_000 // step) * step
        minutes = list(range(first, end // 60_000 + 1, step))
        bars = [
            {"low": "359000000", "deltaHigh": "50000", "utcTimestampInMinutes": m, "volume": 1}
            for m in minutes
        ]
        payload: dict[str, Any] = {"trendbar": bars[: self.max_bars]}
        if len(bars) > self.max_bars:
            payload["hasMore"] = True
        return Msg.TRENDBARS_RES, payload


def run(
    server: FakeServer,
    scenario: Callable[[CTraderFeed], Awaitable[None]],
    account_id: int | None = None,
) -> None:
    async def main() -> None:
        async with serve(server.handle, "127.0.0.1", 0) as listener:
            port = next(iter(listener.sockets)).getsockname()[1]
            feed = CTraderFeed(
                "id", "secret", "token", account_id, f"ws://127.0.0.1:{port}", clock=lambda: NOW
            )
            async with feed:
                await scenario(feed)

    asyncio.run(asyncio.wait_for(main(), 20))


async def nothing(feed: CTraderFeed) -> None:
    pass


@pytest.fixture(autouse=True)
def _no_rate_limit(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ctrader, "_HISTORY_INTERVAL", 0.0)


def test_logs_in_to_demo_account_and_finds_gold() -> None:
    server = FakeServer()

    async def scenario(feed: CTraderFeed) -> None:
        assert (feed.broker, feed.symbol_name, feed.symbol_id) == ("TestBroker", "XAUUSD", 41)

    run(server, scenario)
    kinds = [m["payloadType"] for m in server.received]
    assert kinds == [
        Msg.APP_AUTH_REQ,
        Msg.ACCOUNTS_REQ,
        Msg.ACCOUNT_AUTH_REQ,
        Msg.SYMBOLS_REQ,
    ]
    assert server.received[2]["payload"]["ctidTraderAccountId"] == 77


@pytest.mark.parametrize("scope", ["SCOPE_TRADE", 1, None])
def test_token_that_can_trade_is_rejected_before_account_login(scope: object) -> None:
    server = FakeServer()
    server.accounts["permissionScope"] = scope
    with pytest.raises(FeedRejected, match="не ограничен просмотром"):
        run(server, nothing)
    assert Msg.ACCOUNT_AUTH_REQ not in [m["payloadType"] for m in server.received]


def test_live_account_is_never_used() -> None:
    server = FakeServer()
    server.accounts["ctidTraderAccount"] = [{**DEMO, "isLive": True}]
    with pytest.raises(FeedRejected, match="демо-счёт не найден"):
        run(server, nothing)
    with pytest.raises(FeedRejected, match="демо-счёт не найден"):
        run(server, nothing, account_id=77)


def test_several_demo_accounts_need_a_choice() -> None:
    server = FakeServer()
    server.accounts["ctidTraderAccount"] = [DEMO, {**DEMO, "ctidTraderAccountId": 78}]
    with pytest.raises(FeedRejected, match=r"77 \(TestBroker\), 78 \(TestBroker\)"):
        run(server, nothing)
    run(server, nothing, account_id=78)


def test_unapproved_application_is_explained() -> None:
    server = FakeServer()
    server.errors[Msg.APP_AUTH_REQ] = "CH_CLIENT_AUTH_FAILURE"
    with pytest.raises(FeedRejected, match="не одобрено"):
        run(server, nothing)


def test_missing_gold_shows_similar_names() -> None:
    server = FakeServer()
    server.symbols = [{"symbolId": 5, "symbolName": "XAUEUR"}]
    with pytest.raises(FeedRejected, match="XAUEUR"):
        run(server, nothing)


def test_quotes_join_partial_updates() -> None:
    server = FakeServer()
    stamp = int(NOW.timestamp() * 1000) + 250
    server.spots = [
        {"symbolId": 41, "bid": 359100000, "timestamp": stamp},  # ask ещё неизвестен
        {"symbolId": 41, "ask": "359120000", "timestamp": stamp},
        {"symbolId": 1, "bid": 1, "ask": 2, "timestamp": stamp},  # чужой инструмент
        {"symbolId": 41, "bid": 359110000, "timestamp": stamp},
    ]
    seen = []

    async def scenario(feed: CTraderFeed) -> None:
        with pytest.raises(FeedConnectionLost):
            async for quote in feed.quotes():
                seen.append((quote.bid, quote.ask))
                assert quote.time == NOW + timedelta(milliseconds=250)

    run(server, scenario)
    assert seen == [(3591.0, 3591.2), (3591.1, 3591.2)]


def test_expired_token_during_streaming_leads_to_new_login() -> None:
    server = FakeServer()
    server.after_spots = {"kind": Msg.TOKEN_INVALIDATED, "payload": {}}

    async def scenario(feed: CTraderFeed) -> None:
        with pytest.raises(FeedConnectionLost, match="вхожу заново"):
            async for _ in feed.quotes():
                pass

    run(server, scenario)


def test_garbage_from_server_ends_the_connection() -> None:
    server = FakeServer()
    server.after_spots = {"kind": Msg.SPOT_EVENT, "payload": {"bid": 1}}

    async def scenario(feed: CTraderFeed) -> None:
        with pytest.raises(FeedConnectionLost, match="непонятное сообщение"):
            async for _ in feed.quotes():
                pass

    run(server, scenario)


@pytest.mark.parametrize("max_bars", [10_000, 300])
def test_history_has_no_holes_when_server_limits_requests(max_bars: int) -> None:
    server = FakeServer()
    server.max_bars = max_bars
    start = NOW - timedelta(days=10)
    result: list[Candle] = []

    async def scenario(feed: CTraderFeed) -> None:
        result.extend(await feed.history(Timeframe.M5, start, NOW))

    run(server, scenario)
    assert [c.start for c in result] == [start + n * timedelta(minutes=5) for n in range(2880)]
    assert result[0] == Candle(Timeframe.M5, start, 3590.0, 3590.5, 3590.0, 3590.0)


def test_history_excludes_the_candle_in_progress() -> None:
    result: list[Candle] = []

    async def scenario(feed: CTraderFeed) -> None:
        start = NOW - timedelta(minutes=10)
        result.extend(await feed.history(Timeframe.M5, start, NOW + timedelta(hours=1)))

    run(FakeServer(), scenario)
    assert result[-1].end == NOW
    assert len(result) == 2


def test_other_errors_are_reported() -> None:
    server = FakeServer()
    server.errors[Msg.TRENDBARS_REQ] = "SERVER_IS_UNDER_MAINTENANCE"

    async def scenario(feed: CTraderFeed) -> None:
        with pytest.raises(CTraderError, match="MAINTENANCE"):
            await feed.history(Timeframe.M5, NOW - timedelta(days=1), NOW)

    run(server, scenario)


def test_no_connection() -> None:
    async def main() -> None:
        async with CTraderFeed("id", "secret", "token", url="ws://127.0.0.1:1"):
            pass

    with pytest.raises(FeedConnectionLost, match="нет соединения"):
        asyncio.run(main())
