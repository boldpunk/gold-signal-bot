"""Команды этапа 2: auth, compare, watch."""

from __future__ import annotations

import asyncio
import csv
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path

import numpy as np
import pandas as pd
from pydantic import SecretStr

from goldbot.config import Config, ConfigError
from goldbot.market.archive import ExnessArchive, resample
from goldbot.market.ctrader import CTraderFeed
from goldbot.market.ctrader_auth import TOKEN_FILE, TokenStore, code_from, grant_link
from goldbot.market.reconcile import LIMIT_ATR, Reconciliation, reconcile
from goldbot.market.service import MarketData
from goldbot.market.types import Candle, FeedRejected, MarketFeed, Timeframe
from goldbot.secrets import Secrets

log = logging.getLogger(__name__)

ARCHIVE_DIR = Path("data") / "archive"


def auth(root: Path, secrets: Secrets, redirect_uri: str) -> None:
    client_id, _ = _credentials(secrets)
    print("1. Откройте ссылку в браузере и войдите в cTrader ID:\n")
    print(f"   {grant_link(client_id, redirect_uri)}\n")
    print("2. Отметьте только ДЕМО-счёт и нажмите «Allow access».")
    print("3. Скопируйте адрес страницы, на которую перешёл браузер (она может не открыться).")
    print("   Код в нём действует одну минуту.\n")
    answer = input("Вставьте адрес сюда: ")
    token = _token_store(root, secrets).exchange(code_from(answer), redirect_uri)
    print(f"Готово: доступ только на просмотр, до {token.expires_at:%d.%m.%Y}, продлевается сам.")


def compare(root: Path, config: Config, secrets: Secrets, days: int) -> bool:
    """Сверка с XAUUSDm. Возвращает, подходит ли источник."""
    today = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=days)
    print("Загружаю архив Exness, первый раз это несколько минут...")
    minutes = ExnessArchive(root / ARCHIVE_DIR, config.instrument.symbol).minutes(start, today)
    archive = resample(minutes, Timeframe.M5)
    if archive.empty:
        raise ConfigError("В архиве Exness нет данных за этот период")
    end = archive.index[-1].to_pydatetime() + Timeframe.M5.delta
    candles = asyncio.run(_download(root, secrets, start, end))
    if not candles:
        raise ConfigError("Источник не отдал историю за этот период")
    result = reconcile(_frame(candles), archive)
    _print_reconciliation(result)
    return not result.problems


def watch(root: Path, config: Config, secrets: Secrets, hours: float) -> bool:
    """Запись живых свечей. Возвращает, прошла ли она без потерь."""
    path = root / "data" / f"live_{datetime.now(UTC):%Y%m%d_%H%M%S}.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(["timeframe", "start", "open", "high", "low", "close", "ready"])

        def on_candle(candle: Candle, ready: bool) -> None:
            c = candle
            writer.writerow(
                [c.timeframe.name, c.start.isoformat(), c.open, c.high, c.low, c.close, ready]
            )
            file.flush()
            if c.timeframe is Timeframe.M5:
                local = c.end.astimezone(config.time.tz)
                state = "" if ready else "  (история ещё загружается)"
                print(
                    f"{local:%H:%M}  M5  {c.open:.2f} {c.high:.2f} {c.low:.2f} {c.close:.2f}{state}"
                )

        async def open_feed() -> MarketFeed:
            return await _feed(root, secrets)

        data = MarketData(open_feed, config.market, on_candle, lambda text: log.warning("%s", text))
        print(f"Записываю {hours:g} ч в {path}. Остановить раньше: Ctrl+C")
        try:
            asyncio.run(_run_for(data, hours))
        except KeyboardInterrupt:
            print("\nОстановлено.")
        except BaseExceptionGroup as group:
            rejected, other = group.split(FeedRejected)
            if rejected is None or other is not None:
                raise
            raise ConfigError(str(_leaf(rejected))) from None
    return _print_health(data)


async def _run_for(data: MarketData, hours: float) -> None:
    try:
        async with asyncio.timeout(hours * 3600):
            await data.run()
    except TimeoutError:
        return


async def _download(root: Path, secrets: Secrets, start: datetime, end: datetime) -> list[Candle]:
    async with await _feed(root, secrets) as feed:
        print(f"Источник: {feed.broker}, {feed.symbol_name}")
        return await feed.history(Timeframe.M5, start, end)


async def _feed(root: Path, secrets: Secrets) -> CTraderFeed:
    client_id, client_secret = _credentials(secrets)
    # Обновление токена — обычный блокирующий запрос, поток котировок ждать не должен.
    token = await asyncio.to_thread(_token_store(root, secrets).current)
    account = secrets.ctrader_account_id
    return CTraderFeed(
        client_id,
        client_secret,
        token.access,
        int(account.get_secret_value()) if account else None,
    )


def _token_store(root: Path, secrets: Secrets) -> TokenStore:
    return TokenStore(root / TOKEN_FILE, *_credentials(secrets))


def _credentials(secrets: Secrets) -> tuple[str, str]:
    def need(name: str, value: SecretStr | None) -> str:
        if value is None:
            raise ConfigError(f"В .env не задан {name}. Как получить — в README, раздел cTrader.")
        return value.get_secret_value()

    return (
        need("CTRADER_CLIENT_ID", secrets.ctrader_client_id),
        need("CTRADER_CLIENT_SECRET", secrets.ctrader_client_secret),
    )


def _frame(candles: list[Candle]) -> pd.DataFrame:
    return pd.DataFrame(
        [(c.open, c.high, c.low, c.close) for c in candles],
        columns=["open", "high", "low", "close"],
        index=pd.DatetimeIndex([c.start for c in candles]),
    )


def _print_reconciliation(r: Reconciliation) -> None:
    print(f"Сравнено свечей M5: {r.candles}, есть у источника: {r.coverage:.1%}")
    print(f"Поправка к цене Exness: {r.offset:+.2f} $, по дням менялась на {r.offset_range:.2f} $")
    print(f"Разброс: {r.spread_of_difference:.3f} $ = {r.ratio:.3f} ATR (допустимо {LIMIT_ATR})")
    print(f"В 1% свечей расхождение больше {r.worst_1_percent:.2f} $; ATR M5 {r.atr:.2f} $")
    if r.problems:
        print("ИСТОЧНИК НЕ ПОДХОДИТ: " + "; ".join(r.problems))
    else:
        print("Источник подходит.")


def _print_health(data: MarketData) -> bool:
    h = data.health
    print(f"Котировок: {h.quotes}, подключений: {h.connections}")
    if h.delays_ms:
        p50, p95 = np.percentile(list(h.delays_ms), [50, 95])
        print(f"Задержка котировок: p50 {p50:.0f} мс, p95 {p95:.0f} мс")
    print(f"Свечей сверено с источником: {h.verified}, исправлено: {h.corrected}")
    return h.verified > 0 and h.corrected <= h.verified * 0.01


def _leaf(error: BaseException) -> BaseException:
    while isinstance(error, BaseExceptionGroup):
        error = error.exceptions[0]
    return error
