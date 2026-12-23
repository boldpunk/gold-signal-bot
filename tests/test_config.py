from __future__ import annotations

from datetime import UTC, datetime, time
from decimal import Decimal
from pathlib import Path

import pytest
from conftest import REPO

from goldbot.config import ConfigError, load_config


def write_local(root: Path, text: str, encoding: str = "utf-8") -> None:
    (root / "config.local.yaml").write_text(text, encoding=encoding)


def test_project_config_is_valid_and_starts_in_demo(root: Path) -> None:
    config = load_config(root)
    assert config.mode == "demo"
    assert config.time.alerts_from == time(8, 0)
    assert config.instrument.min_lot == Decimal("0.01")  # без ошибки float


def test_public_config_has_no_personal_data(root: Path) -> None:
    assert load_config(root).risk.deposit_usd is None


def test_local_config_overrides_only_given_values(root: Path) -> None:
    write_local(root, "risk:\n  deposit_usd: 700\nstrategy:\n  stop:\n    max_atr: 2.5\n")
    config = load_config(root)
    assert config.risk.deposit_usd == 700
    assert config.risk.risk_percent == 1
    assert config.strategy.stop.max_atr == 2.5
    assert config.strategy.stop.min_atr == 0.5


def test_local_example_works(root: Path) -> None:
    write_local(root, (REPO / "config.local.example.yaml").read_text(encoding="utf-8"))
    config = load_config(root)
    assert config.warnings() == []


def test_warns_about_everything_not_set_up(root: Path) -> None:
    write_local(root, "instrument:\n  confirmed: false\n")
    text = "\n".join(load_config(root).warnings())
    assert "Депозит" in text
    assert "MT5" in text


@pytest.mark.parametrize(
    ("local", "expected"),
    [
        ("risk:\n  risk_procent: 1\n", "risk.risk_procent: неизвестный параметр"),
        ("risk:\n  risk_percent: 10\n", "risk.risk_percent"),
        ("risk:\n  risk_percent: 0\n", "risk.risk_percent"),
        ("risk:\n  deposit_usd: -5\n", "risk.deposit_usd"),
        ("risk:\n  deposit_usd: .nan\n", "risk.deposit_usd"),
        ("strategy:\n  min_rr: .inf\n", "strategy.min_rr"),
        ("strategy:\n  chase_min_rr: 1.6\n", "chase_min_rr не может быть больше min_rr"),
        ("strategy:\n  stop:\n    min_atr: 4\n", "min_atr должен быть меньше max_atr"),
        ("instrument:\n  lot_step: 0.03\n", "min_lot должен делиться на lot_step"),
        ("time:\n  display_timezone: Asia/Tashkentt\n", "неизвестный часовой пояс"),
        ("time:\n  alerts_from: 12:00\n", "время пишется в кавычках"),
        ('time:\n  alerts_from: "16:00"\n', "совпадают"),
        ("ai:\n  summary_stale_minutes: 10\n", "summary_stale_minutes должен быть больше"),
        ("mode: Live\n", "mode"),
        ("mode: live\n", "режим live закрыт"),
        ("market:\n", "market"),
        ("- 1\n- 2\n", "параметр: значение"),
        ("risk: [\n", "ошибка в разметке YAML"),
    ],
)
def test_bad_values_stop_the_start_with_a_clear_message(
    root: Path, local: str, expected: str
) -> None:
    write_local(root, local)
    with pytest.raises(ConfigError, match=expected.replace(".", r"\.")):
        load_config(root)


def test_missing_parameter_is_named(root: Path) -> None:
    path = root / "config.yaml"
    path.write_text(
        path.read_text(encoding="utf-8").replace("  min_rr: 1.5", "  # min_rr"), encoding="utf-8"
    )
    with pytest.raises(ConfigError, match=r"strategy\.min_rr: параметр не задан"):
        load_config(root)


def test_missing_config_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="Не найден файл"):
        load_config(tmp_path)


def test_empty_local_config_is_ignored(root: Path) -> None:
    write_local(root, "# пока пусто\n")
    assert load_config(root).mode == "demo"


def test_notepad_encodings(root: Path) -> None:
    write_local(root, "risk:\n  deposit_usd: 500 # депозит\n", encoding="utf-8-sig")
    assert load_config(root).risk.deposit_usd == 500
    write_local(root, "# депозит\nmode: demo\n", encoding="cp1251")
    with pytest.raises(ConfigError, match="UTF-8"):
        load_config(root)


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        ("2026-12-22 12:59", False),  # зима: 18:00–02:00 по Ташкенту
        ("2026-12-22 13:00", True),
        ("2026-12-22 20:59", True),
        ("2026-12-22 21:00", False),
        ("2026-07-15 12:00", True),  # лето: на час раньше
        ("2026-07-15 20:00", False),
    ],
)
def test_alert_hours_follow_new_york(root: Path, moment: str, expected: bool) -> None:
    at = datetime.fromisoformat(moment).replace(tzinfo=UTC)
    assert load_config(root).time.alerts_allowed(at) is expected


def test_alert_window_across_midnight(root: Path) -> None:
    write_local(
        root,
        'time:\n  alerts_timezone: Asia/Tashkent\n  alerts_from: "18:00"\n  alerts_to: "02:00"\n',
    )
    config = load_config(root).time
    assert config.alerts_allowed(datetime(2026, 12, 22, 20, 59, tzinfo=UTC))
    assert not config.alerts_allowed(datetime(2026, 12, 22, 21, 0, tzinfo=UTC))
    start, end = config.alert_window(datetime(2026, 12, 22, 14, 0, tzinfo=UTC))
    assert (end - start).total_seconds() == 8 * 3600
