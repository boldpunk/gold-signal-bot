from __future__ import annotations

import logging
from pathlib import Path

import pytest
from conftest import REPO

from goldbot.__main__ import main
from goldbot.config import ConfigError, LoggingConfig, load_config
from goldbot.logs import setup_logging
from goldbot.secrets import Secrets, load_secrets

# Собраны из частей, чтобы проверка «в git нет секретов» не приняла их за настоящие.
BOT_TOKEN = "123456789" + ":" + "AAE-fake_token_for_tests_0123456789"
CLAUDE_KEY = "sk-ant-" + "fake-key-for-tests"


def write_env(root: Path, text: str) -> None:
    (root / ".env").write_text(text, encoding="utf-8")


def start_logging(root: Path, *secrets: str) -> Path:
    return setup_logging(load_config(root).logging, root, secrets)


def test_env_is_read_and_blank_means_unset(root: Path) -> None:
    write_env(root, f"TELEGRAM_TOKEN={BOT_TOKEN}\nCHAT_ID= 42 \nCTRADER_CLIENT_ID=\n")
    secrets = load_secrets(root)
    status = secrets.status()
    assert status["TELEGRAM_TOKEN"]
    assert not status["CTRADER_CLIENT_ID"]
    assert not status["ANTHROPIC_API_KEY"]
    assert sorted(secrets.values()) == sorted([BOT_TOKEN, "42"])


def test_missing_env_file_is_fine(root: Path) -> None:
    assert not any(load_secrets(root).status().values())


def test_env_example_lists_every_secret() -> None:
    lines = (REPO / ".env.example").read_text(encoding="utf-8").splitlines()
    names = {line for line in lines if line and not line.startswith("#")}
    assert names == {f"{name.upper()}=" for name in Secrets.model_fields}


def test_secret_values_are_not_printed(root: Path) -> None:
    write_env(root, f"TELEGRAM_TOKEN={BOT_TOKEN}\n")
    assert BOT_TOKEN not in repr(load_secrets(root))


def test_bad_chat_id_error_does_not_reveal_value(root: Path) -> None:
    write_env(root, f"CHAT_ID={BOT_TOKEN}\n")
    with pytest.raises(ConfigError, match="CHAT_ID") as caught:
        load_secrets(root)
    assert BOT_TOKEN not in str(caught.value)


def test_secrets_are_masked_everywhere_in_logs(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = start_logging(root, "feed-key-1", "feed-key-1-long")
    log = logging.getLogger("test")
    log.info("в тексте feed-key-1-long")
    log.info("в аргументе %s", "feed-key-1")
    try:
        raise RuntimeError("в трассировке feed-key-1-long")
    except RuntimeError:
        log.exception("сбой")

    for output in (path.read_text(encoding="utf-8"), capsys.readouterr().err):
        assert "feed-key" not in output
        assert "-long" not in output
        assert output.count("***") >= 3
        assert "RuntimeError" in output


@pytest.mark.parametrize(
    "text",
    [
        f"POST https://api.telegram.org/bot{BOT_TOKEN}/sendMessage",
        f"token={BOT_TOKEN}",
        f"x-api-key: {CLAUDE_KEY}",
        "Authorization: Bearer " + "abcdef1234567890",
    ],
)
def test_unknown_keys_are_masked_by_shape(root: Path, text: str) -> None:
    path = start_logging(root)
    logging.getLogger("test").info(text)
    output = path.read_text(encoding="utf-8")
    assert "***" in output
    for secret in (BOT_TOKEN, CLAUDE_KEY, "abcdef1234567890"):
        assert secret not in output


def test_ordinary_text_is_not_masked(root: Path) -> None:
    path = start_logging(root)
    logging.getLogger("test").info("2026-12-23 19:45:00 вход 3591.8–3592.6, стоп 3588.4")
    assert "вход 3591.8–3592.6, стоп 3588.4" in path.read_text(encoding="utf-8")


def test_repeated_setup_does_not_duplicate_lines(root: Path) -> None:
    start_logging(root)
    path = start_logging(root)
    logging.getLogger("test").info("один раз")
    assert path.read_text(encoding="utf-8").count("один раз") == 1


def test_log_rotation_limits_size(root: Path) -> None:
    config = LoggingConfig(level="INFO", directory=Path("logs"), max_megabytes=1, backups=2)
    path = setup_logging(config, root, [])
    logging.getLogger().handlers[0].setLevel(logging.CRITICAL)  # не засорять консоль
    for _ in range(45):
        logging.getLogger("test").info("x" * 100_000)
    files = sorted(file.name for file in path.parent.iterdir())
    assert files == ["goldbot.log", "goldbot.log.1", "goldbot.log.2"]
    assert all(file.stat().st_size <= 1024 * 1024 for file in path.parent.iterdir())


def test_http_libraries_do_not_log_urls(root: Path) -> None:
    path = start_logging(root)
    logging.getLogger("httpx").info("HTTP Request: GET https://example.com/key")
    assert "example.com" not in path.read_text(encoding="utf-8")


def test_check_command_reports_without_values(
    root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_env(root, f"TELEGRAM_TOKEN={BOT_TOKEN}\n")
    assert main(["--root", str(root), "check"]) == 0
    output = capsys.readouterr()
    assert "TELEGRAM_TOKEN: задан" in output.out
    assert "CTRADER_CLIENT_ID: не задан" in output.out
    assert BOT_TOKEN not in output.out + output.err


def test_check_command_fails_on_bad_config(root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (root / "config.local.yaml").write_text("mod: demo\n", encoding="utf-8")
    assert main(["--root", str(root), "check"]) == 1
    assert "mod: неизвестный параметр" in capsys.readouterr().err
