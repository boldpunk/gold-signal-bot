"""Архив тиков Exness: реальные bid и ask по XAUUSDm с задержкой в сутки.

Месяц тиков (сотни мегабайт) один раз сворачивается в минутные свечи,
дальше используется маленький файл из кэша.
"""

from __future__ import annotations

import logging
import zipfile
from datetime import UTC, date, datetime
from pathlib import Path

import httpx
import numpy as np
import pandas as pd

from goldbot.market.types import Timeframe

log = logging.getLogger(__name__)

BASE_URL = "https://ticks.ex2archive.com/ticks"
_CHUNK_ROWS = 1_000_000
_COLUMNS = ["open", "high", "low", "close", "spread", "ticks"]


class ArchiveError(Exception):
    """Архив недоступен или файл повреждён."""


class ExnessArchive:
    def __init__(self, directory: Path, symbol: str = "XAUUSDm") -> None:
        self._directory = directory
        self._symbol = symbol

    def minutes(self, start: datetime, end: datetime) -> pd.DataFrame:
        """Минутные свечи по bid с началом в [start, end); индекс — время UTC."""
        months = pd.period_range(_naive(start), _naive(end), freq="M")
        frames = [self._month(date(m.year, m.month, 1)) for m in months]
        joined = pd.concat(frames)
        return joined.loc[(joined.index >= start) & (joined.index < end)]

    def _month(self, month: date) -> pd.DataFrame:
        cache = self._directory / f"{self._symbol}_{month:%Y_%m}_M1.csv.gz"
        # Текущий месяц дополняется каждый день, поэтому живёт в кэше до конца суток.
        now = datetime.now(UTC)
        if cache.exists():
            saved = datetime.fromtimestamp(cache.stat().st_mtime, UTC)
            month_was_over = (saved.year, saved.month) > (month.year, month.month)
            if (month_was_over and saved.day > 1) or saved.date() == now.date():
                frame = pd.read_csv(cache, index_col="time", parse_dates=["time"])
                return frame[_COLUMNS]
        self._directory.mkdir(parents=True, exist_ok=True)
        ticks = cache.with_name(f"{self._symbol}_{month:%Y_%m}.zip.part")
        try:
            self._download(month, ticks)
            frame = ticks_to_minutes(ticks)
        finally:
            ticks.unlink(missing_ok=True)
        partial = cache.with_name("part_" + cache.name)
        frame.to_csv(partial, index_label="time", compression="gzip")
        partial.replace(cache)
        return frame

    def _download(self, month: date, target: Path) -> None:
        name = f"Exness_{self._symbol}_{month:%Y_%m}.zip"
        url = f"{BASE_URL}/{self._symbol}/{month:%Y/%m}/{name}"
        log.info("Скачиваю %s", name)
        try:
            with httpx.stream("GET", url, timeout=60, follow_redirects=True) as response:
                response.raise_for_status()
                with target.open("wb") as file:
                    for part in response.iter_bytes(1 << 20):
                        file.write(part)
        except httpx.HTTPError as error:
            raise ArchiveError(f"Не удалось скачать {name}: {error}") from error


def ticks_to_minutes(path: Path) -> pd.DataFrame:
    """Сворачивает zip с тиками в минутные свечи по bid."""
    parts = []
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
            if len(names) != 1:
                raise ArchiveError(f"{path.name}: ожидался один файл внутри, найдено {len(names)}")
            with archive.open(names[0]) as file:
                chunks = pd.read_csv(
                    file, usecols=["Timestamp", "Bid", "Ask"], chunksize=_CHUNK_ROWS
                )
                parts = [_chunk_to_minutes(chunk) for chunk in chunks]
    except (zipfile.BadZipFile, ValueError) as error:
        raise ArchiveError(f"{path.name}: файл повреждён или изменился формат") from error
    if not parts:
        raise ArchiveError(f"{path.name}: файл пуст")
    # Минута на стыке двух кусков встречается дважды.
    joined = pd.concat(parts)
    joined["weighted"] = joined["spread"] * joined["ticks"]
    result = joined.groupby(level=0).agg(
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        weighted=("weighted", "sum"),
        ticks=("ticks", "sum"),
    )
    result["spread"] = (result.pop("weighted") / result["ticks"]).round(3)
    return result[_COLUMNS]


def _chunk_to_minutes(chunk: pd.DataFrame) -> pd.DataFrame:
    minute = pd.to_datetime(chunk["Timestamp"].str.slice(0, 16), format="%Y-%m-%d %H:%M", utc=True)
    data = pd.DataFrame(
        {"bid": chunk["Bid"].to_numpy(), "spread": (chunk["Ask"] - chunk["Bid"]).to_numpy()},
        index=pd.DatetimeIndex(minute, name="time"),
    )
    if not np.isfinite(data.to_numpy()).all() or not data.index.is_monotonic_increasing:
        raise ArchiveError("В архиве пропуски или нарушен порядок тиков")
    grouped = data.groupby(level=0)
    return grouped.agg(
        open=("bid", "first"),
        high=("bid", "max"),
        low=("bid", "min"),
        close=("bid", "last"),
        spread=("spread", "mean"),
        ticks=("bid", "size"),
    )


def resample(minutes: pd.DataFrame, timeframe: Timeframe) -> pd.DataFrame:
    """Минутные свечи в более крупные. Пустые интервалы не создаются."""
    start = pd.DatetimeIndex(minutes.index).floor(timeframe.delta)
    return minutes.groupby(start).agg(
        open=("open", "first"), high=("high", "max"), low=("low", "min"), close=("close", "last")
    )


def _naive(moment: datetime) -> datetime:
    return moment.astimezone(UTC).replace(tzinfo=None)
