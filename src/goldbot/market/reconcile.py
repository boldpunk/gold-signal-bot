"""Сверка источника цен с XAUUSDm по архиву Exness (docs/TZ.md, раздел 4)."""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np
import pandas as pd

from goldbot.market.sessions import trading_day

LIMIT_ATR = 0.1
_MIN_CANDLES = 1000
_MIN_COVERAGE = 0.98


@dataclass(frozen=True, slots=True)
class Reconciliation:
    candles: int
    coverage: float  # доля свечей архива, которые есть у источника
    offset: float  # последняя дневная поправка: архив минус источник
    offset_range: float  # разброс дневных поправок
    spread_of_difference: float  # стандартное отклонение после поправки
    worst_1_percent: float  # 99-й процентиль отклонения по модулю
    atr: float
    shift: int  # на сколько свечей M5 источник сдвинут относительно архива

    @property
    def ratio(self) -> float:
        return self.spread_of_difference / self.atr

    @property
    def problems(self) -> list[str]:
        found = []
        if self.candles < _MIN_CANDLES:
            found.append(f"мало данных: {self.candles} свечей, нужно {_MIN_CANDLES}")
        if self.coverage < _MIN_COVERAGE:
            found.append(f"у источника нет {1 - self.coverage:.1%} свечей")
        if self.shift != 0:
            found.append(f"время сдвинуто на {self.shift} свечей M5")
        if not self.ratio <= LIMIT_ATR:
            found.append(f"разброс {self.ratio:.3f} ATR больше {LIMIT_ATR} ATR")
        return found


def reconcile(source: pd.DataFrame, archive: pd.DataFrame) -> Reconciliation:
    """Сравнивает закрытия M5.

    Поправка каждого дня берётся из предыдущего, как в живом боте: поправка по
    самим проверяемым данным показала бы результат лучше настоящего.
    """
    common = archive.index.intersection(source.index)
    difference = (archive["close"] - source["close"]).loc[common]
    if len(common) < 2:
        raise ValueError("Нет общих свечей для сравнения")
    days = pd.Series([trading_day(t.to_pydatetime()) for t in common], index=common)
    daily = difference.groupby(days).median()
    residual = (difference - days.map(daily.shift(1))).dropna()
    if residual.empty:
        raise ValueError("Для сверки нужно минимум два торговых дня")
    return Reconciliation(
        candles=len(residual),
        coverage=len(common) / len(archive),
        offset=float(daily.iloc[-1]),
        offset_range=float(daily.max() - daily.min()),
        spread_of_difference=float(residual.std()),
        worst_1_percent=float(residual.abs().quantile(0.99)),
        atr=float(atr(archive).loc[residual.index].median()),
        shift=_best_shift(source, archive),
    )


def atr(candles: pd.DataFrame, period: int = 14) -> pd.Series[float]:
    """ATR Уайлдера."""
    previous = candles["close"].shift(1)
    ranges = pd.concat(
        [
            candles["high"] - candles["low"],
            (candles["high"] - previous).abs(),
            (candles["low"] - previous).abs(),
        ],
        axis=1,
    )
    return ranges.max(axis=1).ewm(alpha=1 / period, adjust=False).mean()


def _best_shift(source: pd.DataFrame, archive: pd.DataFrame) -> int:
    """Сдвиг, при котором ряды похожи сильнее всего. Не 0 — ошибка часов или пояса."""
    step = pd.Timedelta(minutes=5)
    per_hour = 12
    candidates = [0, -1, 1, *(sign * per_hour * n for n in range(1, 4) for sign in (-1, 1))]

    def noise(shift: int) -> float:
        moved = source["close"].shift(freq=-shift * step)
        value = float((archive["close"] - moved).dropna().diff().std())
        return value if np.isfinite(value) else float("inf")

    return min(candidates, key=noise)
