from __future__ import annotations

import zipfile
from datetime import UTC, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from goldbot.market import archive, sessions
from goldbot.market.archive import ArchiveError, ExnessArchive, resample, ticks_to_minutes
from goldbot.market.reconcile import atr, reconcile
from goldbot.market.types import Timeframe

HEADER = '"Exness","Symbol","Timestamp","Bid","Ask"\n'


def make_zip(path: Path, rows: list[tuple[str, float, float]], header: str = HEADER) -> Path:
    lines = [f'"exness","XAUUSDm","{moment}Z",{bid},{ask}\n' for moment, bid, ask in rows]
    with zipfile.ZipFile(path, "w") as file:
        file.writestr("ticks.csv", header + "".join(lines))
    return path


ROWS = [
    ("2026-12-01 00:00:00.045", 10.0, 10.2),
    ("2026-12-01 00:00:30.000", 12.0, 12.2),
    ("2026-12-01 00:00:59.999", 9.0, 9.5),
    ("2026-12-01 00:01:00.000", 11.0, 11.2),
    ("2026-12-01 00:05:00.000", 13.0, 13.2),
]


@pytest.mark.parametrize("chunk", [1, 2, 1000])
def test_ticks_become_minutes_for_any_chunk_size(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, chunk: int
) -> None:
    monkeypatch.setattr(archive, "_CHUNK_ROWS", chunk)
    minutes = ticks_to_minutes(make_zip(tmp_path / "t.zip", ROWS))
    first = minutes.iloc[0]
    assert list(first[["open", "high", "low", "close", "ticks"]]) == [10, 12, 9, 9, 3]
    assert first["spread"] == pytest.approx(0.3)
    assert len(minutes) == 3
    five = resample(minutes, Timeframe.M5)
    assert list(five.iloc[0]) == [10, 12, 9, 11]
    assert five.index[1] == pd.Timestamp("2026-12-01 00:05", tz="UTC")


def test_bad_archives_are_reported(tmp_path: Path) -> None:
    broken = tmp_path / "broken.zip"
    broken.write_bytes(b"not a zip")
    disordered = make_zip(tmp_path / "order.zip", [ROWS[3], ROWS[0]])
    renamed = make_zip(tmp_path / "columns.zip", ROWS, '"a","b","Time","Bid","Ask"\n')
    for path in (broken, disordered, renamed):
        with pytest.raises(ArchiveError):
            ticks_to_minutes(path)


def test_month_is_downloaded_once(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    downloads = []

    def fake(self: ExnessArchive, month: object, target: Path) -> None:
        downloads.append(month)
        make_zip(target, ROWS)

    monkeypatch.setattr(ExnessArchive, "_download", fake)
    start, end = (datetime(2026, 12, 1, 0, m, tzinfo=UTC) for m in (0, 5))
    first = ExnessArchive(tmp_path).minutes(start, end)
    second = ExnessArchive(tmp_path).minutes(start, end)
    assert len(downloads) == 1
    assert len(first) == 2  # 00:05 не входит
    pd.testing.assert_frame_equal(first, second, check_freq=False)
    assert [p.name for p in tmp_path.iterdir()] == ["XAUUSDm_2026_12_M1.csv.gz"]


@pytest.fixture(scope="module")
def market() -> pd.DataFrame:
    index = pd.date_range("2026-12-06 23:00", "2026-12-18 21:55", freq="5min", tz="UTC")
    index = index[[sessions.is_open(t.to_pydatetime()) for t in index]]
    close = 3600 + np.random.default_rng(1).normal(0, 3, len(index)).cumsum()
    return pd.DataFrame(
        {"open": close, "high": close + 2.5, "low": close - 2.5, "close": close}, index=index
    )


def test_constant_offset_is_accepted(market: pd.DataFrame) -> None:
    result = reconcile(market - 1.7, market)
    assert result.problems == []
    assert result.offset == pytest.approx(1.7)
    assert result.ratio == pytest.approx(0, abs=1e-9)
    assert result.coverage == 1


def test_noise_is_measured_against_atr(market: pd.DataFrame) -> None:
    noise = np.random.default_rng(2).normal(0, 1, len(market))
    result = reconcile(market.add(noise, axis=0), market)
    assert result.spread_of_difference == pytest.approx(1, abs=0.1)
    assert any("ATR" in p for p in result.problems)


def test_offset_that_jumps_every_day_is_not_hidden(market: pd.DataFrame) -> None:
    jump = pd.Series([t.day % 2 * 3.0 for t in market.index], index=market.index)
    assert any("ATR" in p for p in reconcile(market.add(jump, axis=0), market).problems)


@pytest.mark.parametrize("shift", [1, -1, 24])
def test_time_shift_is_found(market: pd.DataFrame, shift: int) -> None:
    moved = market.shift(freq=pd.Timedelta(minutes=5 * shift))
    result = reconcile(moved, market)
    assert result.shift == shift
    assert any("время сдвинуто" in p for p in result.problems)


def test_missing_candles_are_a_problem(market: pd.DataFrame) -> None:
    result = reconcile(market.iloc[::2], market)
    assert any("нет 50" in p for p in result.problems)


def test_too_little_data(market: pd.DataFrame) -> None:
    assert any("мало данных" in p for p in reconcile(market[-600:], market[-600:]).problems)
    with pytest.raises(ValueError, match="Нет общих"):
        reconcile(market[:10], market[20:])


def test_atr_of_constant_range(market: pd.DataFrame) -> None:
    flat = market.assign(close=100.0, high=102.0, low=99.0)
    assert atr(flat).iloc[-1] == pytest.approx(3)
