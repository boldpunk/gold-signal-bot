"""Настройки бота: config.yaml, поверх него личный config.local.yaml.

Опечатка в имени параметра или недопустимое число останавливают запуск:
молча принятая ошибка здесь стоила бы денег.
"""

from __future__ import annotations

from datetime import datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal, Self
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

CONFIG_FILE = "config.yaml"
LOCAL_CONFIG_FILE = "config.local.yaml"

PositiveInt = Annotated[int, Field(gt=0)]
PositiveFloat = Annotated[float, Field(gt=0, allow_inf_nan=False)]
PositiveDecimal = Annotated[Decimal, Field(gt=0, allow_inf_nan=False)]


class ConfigError(Exception):
    """Настройки нельзя использовать. Текст понятен пользователю."""


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class TimeConfig(Section):
    display_timezone: str
    alerts_timezone: str
    alerts_from: time
    alerts_to: time

    @field_validator("display_timezone", "alerts_timezone")
    @classmethod
    def _known_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError) as error:
            raise ValueError(f"неизвестный часовой пояс «{value}»") from error
        return value

    @field_validator("alerts_from", "alerts_to", mode="before")
    @classmethod
    def _quoted_time(cls, value: Any) -> Any:
        # YAML читает 12:00 без кавычек как число 720 (шестидесятеричная запись).
        if not isinstance(value, str | time):
            raise ValueError('время пишется в кавычках: "12:00"')
        return value

    @model_validator(mode="after")
    def _window_not_empty(self) -> Self:
        if self.alerts_from == self.alerts_to:
            raise ValueError("alerts_from и alerts_to совпадают")
        return self

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.display_timezone)

    def alerts_allowed(self, moment: datetime) -> bool:
        """Попадает ли момент в часы алертов. Окно может переходить через полночь."""
        now = moment.astimezone(ZoneInfo(self.alerts_timezone)).time()
        if self.alerts_from < self.alerts_to:
            return self.alerts_from <= now < self.alerts_to
        return now >= self.alerts_from or now < self.alerts_to

    def alert_window(self, moment: datetime) -> tuple[datetime, datetime]:
        """Ближайшее к моменту окно алертов в часовом поясе показа."""
        zone = ZoneInfo(self.alerts_timezone)
        day = moment.astimezone(zone).date()
        start = datetime.combine(day, self.alerts_from, zone)
        end = datetime.combine(day, self.alerts_to, zone)
        if self.alerts_from > self.alerts_to:
            end = datetime.combine(day + timedelta(days=1), self.alerts_to, zone)
        return start.astimezone(self.tz), end.astimezone(self.tz)


class InstrumentConfig(Section):
    symbol: Annotated[str, Field(min_length=1)]
    contract_size: PositiveDecimal
    min_lot: PositiveDecimal
    lot_step: PositiveDecimal
    typical_spread: PositiveDecimal
    confirmed: bool

    @model_validator(mode="after")
    def _min_lot_fits_step(self) -> Self:
        if self.min_lot % self.lot_step != 0:
            raise ValueError("min_lot должен делиться на lot_step без остатка")
        return self


class RiskConfig(Section):
    deposit_usd: PositiveDecimal | None
    # Больше 5% на сделку почти всегда опечатка (10 вместо 1.0).
    risk_percent: Annotated[Decimal, Field(gt=0, le=5, allow_inf_nan=False)]


class MarketConfig(Section):
    provider: Literal["ctrader"]
    history_bars: Annotated[int, Field(ge=500)]
    candle_close_grace_ms: Annotated[int, Field(ge=0, le=1500)]
    stale_quote_seconds: PositiveInt
    no_data_alert_seconds: PositiveInt
    max_clock_drift_ms: PositiveInt
    offset_max_age_hours: PositiveInt
    session_break_quiet_minutes: Annotated[int, Field(ge=0)]


class LevelConfig(Section):
    lookback_bars: PositiveInt
    min_touches: Annotated[int, Field(ge=2)]
    min_touch_gap_bars: PositiveInt
    width_atr: PositiveFloat
    max_breaks: PositiveInt


class PullbackConfig(Section):
    touch_lookback_bars: PositiveInt
    max_close_distance_atr: PositiveFloat


class RetestConfig(Section):
    max_bars: PositiveInt


class StopConfig(Section):
    buffer_atr: PositiveFloat
    min_atr: PositiveFloat
    min_spreads: PositiveFloat
    max_atr: PositiveFloat

    @model_validator(mode="after")
    def _min_below_max(self) -> Self:
        if self.min_atr >= self.max_atr:
            raise ValueError("min_atr должен быть меньше max_atr")
        return self


class StrategyConfig(Section):
    atr_period: Annotated[int, Field(ge=2)]
    swing_bars: PositiveInt
    level: LevelConfig
    breakout_atr: PositiveFloat
    pullback: PullbackConfig
    retest: RetestConfig
    entry_half_width_atr: PositiveFloat
    stop: StopConfig
    min_rr: PositiveFloat
    chase_min_rr: PositiveFloat
    chase_max_stop_fraction: PositiveFloat

    @model_validator(mode="after")
    def _chase_below_min_rr(self) -> Self:
        if self.chase_min_rr > self.min_rr:
            raise ValueError("chase_min_rr не может быть больше min_rr")
        return self


class FiltersConfig(Section):
    spread_median_multiple: Annotated[float, Field(gt=1, allow_inf_nan=False)]
    spread_median_hours: PositiveInt
    news_minutes_before: Annotated[int, Field(ge=0)]
    news_minutes_after: Annotated[int, Field(ge=0)]
    fomc_minutes_after: Annotated[int, Field(ge=0)]
    same_level_cooldown_minutes: Annotated[int, Field(ge=0)]
    max_active_per_direction: PositiveInt
    daily_stop_streak: PositiveInt
    signal_ttl_minutes: PositiveInt


class AiConfig(Section):
    enabled: bool
    news_model: Annotated[str, Field(min_length=1)]
    review_model: Annotated[str, Field(min_length=1)]
    summary_interval_minutes: PositiveInt
    summary_stale_minutes: PositiveInt
    daily_budget_usd: Annotated[Decimal, Field(ge=0, allow_inf_nan=False)]

    @model_validator(mode="after")
    def _stale_after_interval(self) -> Self:
        if self.summary_stale_minutes <= self.summary_interval_minutes:
            raise ValueError("summary_stale_minutes должен быть больше summary_interval_minutes")
        return self


class LoggingConfig(Section):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR"]
    directory: Path
    max_megabytes: PositiveInt
    backups: PositiveInt


class Config(Section):
    mode: Literal["demo", "live"]
    time: TimeConfig
    instrument: InstrumentConfig
    risk: RiskConfig
    market: MarketConfig
    strategy: StrategyConfig
    filters: FiltersConfig
    ai: AiConfig
    logging: LoggingConfig

    @field_validator("mode")
    @classmethod
    def _live_is_locked(cls, value: str) -> str:
        # Проверка допуска (docs/TZ.md, раздел 10) появится на этапе 8.
        if value == "live":
            raise ValueError("режим live закрыт, пока стратегия не прошла допуск")
        return value

    def warnings(self) -> list[str]:
        """Что ещё не настроено. Запуску не мешает, но пользователь должен знать."""
        found = []
        if self.risk.deposit_usd is None:
            found.append("Депозит не задан: объём в алертах не будет считаться.")
        if not self.instrument.confirmed:
            found.append(f"Спецификация {self.instrument.symbol} не сверена с MT5.")
        return found


def load_config(root: Path) -> Config:
    """Читает config.yaml и, если он есть, накладывает config.local.yaml."""
    data = _read_yaml(root / CONFIG_FILE)
    local = root / LOCAL_CONFIG_FILE
    if local.exists():
        data = _merge(data, _read_yaml(local))
    try:
        return Config.model_validate(data)
    except ValidationError as error:
        raise ConfigError(_describe(error)) from None


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        # utf-8-sig: Блокнот Windows может добавить BOM в начало файла.
        data = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except FileNotFoundError:
        raise ConfigError(f"Не найден файл {path}") from None
    except UnicodeDecodeError:
        raise ConfigError(f"{path.name}: сохраните файл в кодировке UTF-8") from None
    except yaml.YAMLError as error:
        raise ConfigError(f"{path.name}: ошибка в разметке YAML. {error}") from None
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path.name}: ожидались строки вида «параметр: значение»")
    return data


def _merge(base: dict[str, Any], override: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in override.items():
        current = merged.get(key)
        if isinstance(current, dict) and isinstance(value, dict):
            merged[key] = _merge(current, value)
        else:
            merged[key] = value
    return merged


def _describe(error: ValidationError) -> str:
    lines = ["Ошибки в настройках:"]
    for item in error.errors():
        place = ".".join(str(part) for part in item["loc"]) or "(весь файл)"
        match item["type"]:
            case "extra_forbidden":
                reason = "неизвестный параметр, проверьте написание"
            case "missing":
                reason = "параметр не задан"
            case _:
                reason = f"{item['msg'].removeprefix('Value error, ')} (сейчас: {item['input']!r})"
        lines.append(f"  {place}: {reason}")
    return "\n".join(lines)
