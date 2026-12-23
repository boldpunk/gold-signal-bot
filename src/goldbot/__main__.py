"""Запуск: python -m goldbot check"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

from goldbot import __version__
from goldbot.config import ConfigError, load_config
from goldbot.logs import setup_logging
from goldbot.secrets import load_secrets

log = logging.getLogger("goldbot")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="goldbot", description="Сигналы по XAUUSD в Telegram")
    parser.add_argument("command", choices=["check"], help="check: проверить настройки")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="папка с config.yaml")
    args = parser.parse_args(argv)

    # В Windows вывод, перенаправленный в файл, иначе не примет кириллицу.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    try:
        return check(args.root)
    except ConfigError as error:
        print(error, file=sys.stderr)
        return 1


def check(root: Path) -> int:
    config = load_config(root)
    secrets = load_secrets(root)
    log_path = setup_logging(config.logging, root, secrets.values())

    now = datetime.now(UTC)
    local = now.astimezone(config.time.tz)
    print(f"goldbot {__version__}, режим {config.mode}")
    print(f"Время: {now:%Y-%m-%d %H:%M} UTC = {local:%H:%M} {config.time.display_timezone}")
    print(f"Алерты: {config.time.alerts_from:%H:%M}–{config.time.alerts_to:%H:%M}")
    print(f"Логи: {log_path}")
    print("Секреты:")
    for name, is_set in secrets.status().items():
        print(f"  {name}: {'задан' if is_set else 'не задан'}")
    for warning in config.warnings():
        print(f"Внимание: {warning}")
    print("Настройки корректны.")

    log.info("Проверка настроек пройдена, версия %s, режим %s", __version__, config.mode)
    return 0


if __name__ == "__main__":
    sys.exit(main())
