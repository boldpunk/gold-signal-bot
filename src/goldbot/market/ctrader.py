"""Адаптер cTrader Open API: только котировки и история свечей.

Протокол JSON через WebSocket, https://help.ctrader.com/open-api/
Коды сообщений взяты из OpenApiModelMessages.proto. Здесь перечислены только
сообщения для чтения, а токен с правом торговли адаптер отклоняет.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime, timedelta
from enum import IntEnum
from typing import Any, Self

from websockets.asyncio.client import ClientConnection, connect
from websockets.exceptions import WebSocketException

from goldbot.market.types import (
    Candle,
    FeedConnectionLost,
    FeedError,
    FeedRejected,
    Quote,
    Timeframe,
)

log = logging.getLogger(__name__)

DEMO_URL = "wss://demo.ctraderapi.com:5036"

_PRICE_SCALE = 100_000
_REQUEST_TIMEOUT = 20.0
_HEARTBEAT_SECONDS = 10.0
_SILENCE_SECONDS = 45.0  # сервер тоже шлёт пульс; тишина означает мёртвое соединение
_HISTORY_INTERVAL = 0.25  # документация разрешает 5 исторических запросов в секунду
_GOLD_NAMES = ("XAUUSD", "XAU/USD", "GOLD")


class Msg(IntEnum):
    COMMON_ERROR = 50
    HEARTBEAT = 51
    APP_AUTH_REQ = 2100
    APP_AUTH_RES = 2101
    ACCOUNT_AUTH_REQ = 2102
    ACCOUNT_AUTH_RES = 2103
    SYMBOLS_REQ = 2114
    SYMBOLS_RES = 2115
    SPOTS_REQ = 2127
    SPOTS_RES = 2128
    SPOT_EVENT = 2131
    TRENDBARS_REQ = 2137
    TRENDBARS_RES = 2138
    ERROR = 2142
    TOKEN_INVALIDATED = 2147
    CLIENT_DISCONNECT = 2148
    ACCOUNTS_REQ = 2149
    ACCOUNTS_RES = 2150
    ACCOUNT_DISCONNECT = 2164


_PERIODS = {
    Timeframe.M1: 1,
    Timeframe.M5: 5,
    Timeframe.M15: 7,
    Timeframe.H1: 9,
    Timeframe.H4: 10,
}
# Стартовый размер запроса. Предел сервера не документирован: при отказе делим пополам.
_SPANS = {
    Timeframe.M1: timedelta(days=2),
    Timeframe.M5: timedelta(days=7),
    Timeframe.M15: timedelta(days=30),
    Timeframe.H1: timedelta(days=90),
    Timeframe.H4: timedelta(days=180),
}

_FATAL = {
    "CH_CLIENT_AUTH_FAILURE": "приложение ещё не одобрено или неверны CTRADER_CLIENT_ID/SECRET",
    "CH_OA_CLIENT_NOT_FOUND": "приложение с таким CTRADER_CLIENT_ID не найдено",
    "CH_ACCESS_TOKEN_INVALID": "доступ отозван, выполните: python -m goldbot auth",
    "OA_AUTH_TOKEN_EXPIRED": "срок доступа истёк, выполните: python -m goldbot auth",
    "CH_CTID_TRADER_ACCOUNT_NOT_FOUND": "счёт не найден",
    "RET_ACCOUNT_DISABLED": "счёт отключён брокером",
    "RET_NO_SUCH_LOGIN": "счёт больше не существует: демо могло истечь",
}


class CTraderError(FeedError):
    def __init__(self, code: str, description: str) -> None:
        super().__init__(f"cTrader: {code}. {description}".strip())
        self.code = code


class CTraderFeed:
    def __init__(
        self,
        client_id: str,
        client_secret: str,
        access_token: str,
        account_id: int | None = None,
        url: str = DEMO_URL,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._client_id = client_id
        self._client_secret = client_secret
        self._access_token = access_token
        self._account_id = account_id
        self._url = url
        self._clock = clock
        self._socket: ClientConnection | None = None
        self._tasks: list[asyncio.Task[None]] = []
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self._quotes: asyncio.Queue[Quote] = asyncio.Queue()
        self._lost: asyncio.Future[None] | None = None
        self._next_id = 0
        self._last_message = 0.0
        self._history_lock = asyncio.Lock()
        self._last_history = 0.0
        self._bid: float | None = None
        self._ask: float | None = None
        self.symbol_id = 0
        self.symbol_name = ""
        self.broker = ""

    async def __aenter__(self) -> Self:
        try:
            self._socket = await connect(self._url, max_size=32 * 1024 * 1024, open_timeout=20)
        except (OSError, TimeoutError, WebSocketException) as error:
            raise FeedConnectionLost(f"cTrader: нет соединения ({error})") from error
        self._lost = asyncio.get_running_loop().create_future()
        # Ошибку заберёт quotes(); если его не вызвали, предупреждение asyncio не нужно.
        self._lost.add_done_callback(lambda f: f.cancelled() or f.exception())
        self._last_message = time.monotonic()
        self._tasks = [
            asyncio.create_task(self._read(self._socket)),
            asyncio.create_task(self._heartbeat(self._socket)),
        ]
        try:
            await self._log_in()
        except BaseException:
            await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *exc: object) -> None:
        for task in self._tasks:
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        self._tasks = []
        self._fail(FeedConnectionLost("cTrader: соединение закрыто"))
        if self._socket is not None:
            await self._socket.close()
            self._socket = None

    async def quotes(self) -> AsyncIterator[Quote]:
        lost = self._lost
        if lost is None:
            raise FeedConnectionLost("cTrader: соединение не открыто")
        await self._request(
            Msg.SPOTS_REQ,
            Msg.SPOTS_RES,
            symbolId=[self.symbol_id],
            subscribeToSpotTimestamp=True,
        )
        while True:
            getter = asyncio.ensure_future(self._quotes.get())
            try:
                waiting: set[asyncio.Future[Any]] = {getter, lost}
                await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                if not getter.done():
                    lost.result()  # бросает причину обрыва
                yield getter.result()
            finally:
                getter.cancel()

    async def history(self, timeframe: Timeframe, start: datetime, end: datetime) -> list[Candle]:
        found: dict[datetime, Candle] = {}
        span = _SPANS[timeframe]
        upper = end
        while upper > start:
            lower = max(start, upper - span)
            try:
                bars, more = await self._trendbars(timeframe, lower, upper)
            except CTraderError as error:
                if error.code != "INCORRECT_BOUNDARIES" or span <= timeframe.delta * 10:
                    raise
                span /= 2
                continue
            # Ответ обрезан, а какой край потерян, не документировано: берём интервал меньше.
            if more and span > timeframe.delta * 10:
                span /= 2
                continue
            found |= {bar.start: bar for bar in bars}
            upper = lower
        closed_before = min(end, self._clock())
        return [
            found[key]
            for key in sorted(found)
            if start <= key and key + timeframe.delta <= closed_before
        ]

    async def _trendbars(
        self, timeframe: Timeframe, start: datetime, end: datetime
    ) -> tuple[list[Candle], bool]:
        async with self._history_lock:
            wait = self._last_history + _HISTORY_INTERVAL - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            self._last_history = time.monotonic()
        payload = await self._request(
            Msg.TRENDBARS_REQ,
            Msg.TRENDBARS_RES,
            symbolId=self.symbol_id,
            period=_PERIODS[timeframe],
            fromTimestamp=_to_ms(start),
            toTimestamp=_to_ms(end),
        )
        bars = [_candle(timeframe, raw) for raw in payload.get("trendbar", [])]
        return bars, bool(payload.get("hasMore", False))

    async def _log_in(self) -> None:
        await self._send_and_wait(
            Msg.APP_AUTH_REQ,
            Msg.APP_AUTH_RES,
            {"clientId": self._client_id, "clientSecret": self._client_secret},
        )
        accounts = await self._send_and_wait(
            Msg.ACCOUNTS_REQ, Msg.ACCOUNTS_RES, {"accessToken": self._access_token}
        )
        # Пропущенное поле тоже отказ: право просмотра должно быть подтверждено.
        if accounts.get("permissionScope") not in (0, "0", "SCOPE_VIEW"):
            raise FeedRejected(
                "cTrader: выданный доступ не ограничен просмотром. "
                "Отзовите его и выполните: python -m goldbot auth"
            )
        self._account_id = self._choose_account(accounts.get("ctidTraderAccount", []))
        await self._request(
            Msg.ACCOUNT_AUTH_REQ, Msg.ACCOUNT_AUTH_RES, accessToken=self._access_token
        )
        symbols = await self._request(Msg.SYMBOLS_REQ, Msg.SYMBOLS_RES)
        self._choose_symbol(symbols.get("symbol", []))
        log.info("cTrader: %s, %s, счёт демо, только просмотр", self.broker, self.symbol_name)

    def _choose_account(self, accounts: list[dict[str, Any]]) -> int:
        demo = [a for a in accounts if not a.get("isLive", False)]
        if self._account_id is not None:
            demo = [a for a in demo if int(a["ctidTraderAccountId"]) == self._account_id]
        if not demo:
            raise FeedRejected("cTrader: подходящий демо-счёт не найден, откройте его у брокера")
        if len(demo) > 1:
            options = ", ".join(
                f"{a['ctidTraderAccountId']} ({a.get('brokerTitleShort', '?')})" for a in demo
            )
            raise FeedRejected(
                f"cTrader: демо-счетов несколько, впишите нужный в CTRADER_ACCOUNT_ID: {options}"
            )
        self.broker = demo[0].get("brokerTitleShort", "брокер не указан")
        return int(demo[0]["ctidTraderAccountId"])

    def _choose_symbol(self, symbols: list[dict[str, Any]]) -> None:
        by_name = {str(s.get("symbolName", "")).upper(): s for s in symbols}
        for name in _GOLD_NAMES:
            if name in by_name:
                self.symbol_id = int(by_name[name]["symbolId"])
                self.symbol_name = by_name[name]["symbolName"]
                return
        similar = sorted(n for n in by_name if "XAU" in n or "GOLD" in n)
        raise FeedRejected(f"cTrader: XAUUSD у брокера не найден. Похожие: {similar or 'нет'}")

    async def _request(self, kind: Msg, answer: Msg, **payload: Any) -> dict[str, Any]:
        return await self._send_and_wait(
            kind, answer, {"ctidTraderAccountId": self._account_id, **payload}
        )

    async def _send_and_wait(
        self, kind: Msg, answer: Msg, payload: dict[str, Any]
    ) -> dict[str, Any]:
        if self._socket is None or self._lost is None or self._lost.done():
            raise FeedConnectionLost("cTrader: соединение закрыто")
        self._next_id += 1
        message_id = str(self._next_id)
        future: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[message_id] = future
        try:
            await self._socket.send(
                json.dumps({"clientMsgId": message_id, "payloadType": kind, "payload": payload})
            )
            message = await asyncio.wait_for(future, _REQUEST_TIMEOUT)
        except WebSocketException as error:
            raise FeedConnectionLost("cTrader: связь прервалась") from error
        except TimeoutError:
            raise FeedConnectionLost(f"cTrader: нет ответа на {kind.name}") from None
        finally:
            self._pending.pop(message_id, None)
        body = message.get("payload") or {}
        received = message.get("payloadType")
        if received in (Msg.ERROR, Msg.COMMON_ERROR):
            raise _error(body)
        if received != answer:
            raise FeedError(f"cTrader: на {kind.name} пришёл неожиданный ответ {received}")
        return body

    async def _read(self, socket: ClientConnection) -> None:
        reason: FeedError = FeedConnectionLost("cTrader: сервер закрыл соединение")
        try:
            async for raw in socket:
                self._last_message = time.monotonic()
                self._handle(json.loads(raw))
        except WebSocketException as error:
            reason = FeedConnectionLost(f"cTrader: связь прервалась ({error})")
        except FeedError as error:
            reason = error
        except (ValueError, KeyError, TypeError) as error:
            reason = FeedConnectionLost(f"cTrader: непонятное сообщение ({error!r})")
        self._fail(reason)

    def _handle(self, message: dict[str, Any]) -> None:
        kind = message["payloadType"]
        body = message.get("payload") or {}
        if kind == Msg.SPOT_EVENT:
            self._on_spot(body)
            return
        if kind == Msg.HEARTBEAT:
            return
        future = self._pending.get(str(message.get("clientMsgId", "")))
        if future is not None:
            if not future.done():
                future.set_result(message)
            return
        if kind in (Msg.ERROR, Msg.COMMON_ERROR):
            raise _error(body)
        if kind == Msg.TOKEN_INVALIDATED:
            # Срок мог истечь за время долгой связи. При новом входе токен обновится,
            # а если доступ отозван, вход завершится отказом.
            raise FeedConnectionLost("cTrader: токен больше не действует, вхожу заново")
        if kind in (Msg.CLIENT_DISCONNECT, Msg.ACCOUNT_DISCONNECT):
            raise FeedConnectionLost(f"cTrader: сервер отключил нас. {body.get('reason', '')}")

    def _on_spot(self, body: dict[str, Any]) -> None:
        if int(body["symbolId"]) != self.symbol_id:
            return
        # Сервер присылает только изменившуюся сторону.
        if body.get("bid"):
            self._bid = int(body["bid"]) / _PRICE_SCALE
        if body.get("ask"):
            self._ask = int(body["ask"]) / _PRICE_SCALE
        if self._bid is None or self._ask is None:
            return
        stamp = int(body.get("timestamp") or 0)
        moment = datetime.fromtimestamp(stamp / 1000, UTC) if stamp else self._clock()
        self._quotes.put_nowait(Quote(moment, self._bid, self._ask))

    async def _heartbeat(self, socket: ClientConnection) -> None:
        with contextlib.suppress(WebSocketException):
            while True:
                await asyncio.sleep(_HEARTBEAT_SECONDS)
                if time.monotonic() - self._last_message > _SILENCE_SECONDS:
                    self._fail(FeedConnectionLost("cTrader: сервер молчит"))
                    return
                await socket.send(json.dumps({"payloadType": Msg.HEARTBEAT, "payload": {}}))

    def _fail(self, reason: FeedError) -> None:
        if self._lost is not None and not self._lost.done():
            self._lost.set_exception(reason)
        for future in self._pending.values():
            if not future.done():
                future.set_exception(reason)


def _error(body: dict[str, Any]) -> FeedError:
    code = str(body.get("errorCode", "UNKNOWN"))
    if code in _FATAL:
        return FeedRejected(f"cTrader: {_FATAL[code]} ({code})")
    return CTraderError(code, str(body.get("description") or ""))


def _candle(timeframe: Timeframe, raw: dict[str, Any]) -> Candle:
    low = int(raw["low"])
    # protobuf не передаёт нулевые значения, поэтому дельты могут отсутствовать.
    open_, high, close = (
        (low + int(raw.get(name, 0))) / _PRICE_SCALE
        for name in ("deltaOpen", "deltaHigh", "deltaClose")
    )
    moment = datetime.fromtimestamp(int(raw["utcTimestampInMinutes"]) * 60, UTC)
    return Candle(timeframe, timeframe.floor(moment), open_, high, low / _PRICE_SCALE, close)


def _to_ms(moment: datetime) -> int:
    return round(moment.timestamp() * 1000)
