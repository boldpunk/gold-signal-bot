from __future__ import annotations

from datetime import time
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
    assert config.time.alerts_from == time(12, 0)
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
    assert config.instrument.confirmed
    assert [w for w in config.warnings() if "Депозит" in w or "MT5" in w] == []


def test_warns_about_everything_not_set_up(root: Path) -> None:
    text = "\n".join(load_config(root).warnings())
    assert "Депозит" in text
    assert "MT5" in text
    assert "Источник цен" in text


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
        ('time:\n  alerts_from: "22:00"\n', "совпадают"),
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
