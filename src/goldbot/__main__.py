"""Запуск: python -m goldbot check | auth | compare | watch"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import UTC, datetime
from pathlib import Path

from goldbot import __version__
from goldbot.config import Config, ConfigError, load_config
from goldbot.logs import setup_logging
from goldbot.market import commands
from goldbot.market.archive import ArchiveError
from goldbot.market.types import FeedError
from goldbot.secrets import Secrets, load_secrets

log = logging.getLogger("goldbot")

DEFAULT_REDIRECT = "http://localhost:8080/"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="goldbot", description="Сигналы по XAUUSD в Telegram")
    parser.add_argument("--root", type=Path, default=Path.cwd(), help="папка с config.yaml")
    subcommands = parser.add_subparsers(dest="command", required=True)
    subcommands.add_parser("check", help="проверить настройки")
    auth = subcommands.add_parser("auth", help="выдать доступ к cTrader (только просмотр)")
    auth.add_argument("--redirect", default=DEFAULT_REDIRECT, help="Redirect URI приложения")
    compare = subcommands.add_parser("compare", help="сверить источник цен с XAUUSDm")
    compare.add_argument("--days", type=int, default=30, choices=range(7, 366), metavar="7-365")
    watch = subcommands.add_parser("watch", help="записывать живые свечи")
    watch.add_argument("--hours", type=float, default=24)
    args = parser.parse_args(argv)

    # В Windows вывод, перенаправленный в файл, иначе не примет кириллицу.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8")

    try:
        return _run(args)
    except (ConfigError, FeedError, ArchiveError) as error:
        print(error, file=sys.stderr)
        return 1


def _run(args: argparse.Namespace) -> int:
    root: Path = args.root
    config = load_config(root)
    secrets = load_secrets(root)
    log_path = setup_logging(config.logging, root, secrets.values())
    match args.command:
        case "auth":
            commands.auth(root, secrets, args.redirect)
            return 0
        case "compare":
            return 0 if commands.compare(root, config, secrets, args.days) else 2
        case "watch":
            return 0 if commands.watch(root, config, secrets, args.hours) else 2
        case _:
            check(config, secrets, log_path)
            return 0


def check(config: Config, secrets: Secrets, log_path: Path) -> None:
    now = datetime.now(UTC)
    local = now.astimezone(config.time.tz)
    print(f"goldbot {__version__}, режим {config.mode}")
    print(f"Время: {now:%Y-%m-%d %H:%M} UTC = {local:%H:%M} {config.time.display_timezone}")
    start, end = config.time.alert_window(now)
    print(f"Алерты сегодня: {start:%H:%M}–{end:%H:%M} {config.time.display_timezone}")
    print(f"Логи: {log_path}")
    print("Секреты:")
    for name, is_set in secrets.status().items():
        print(f"  {name}: {'задан' if is_set else 'не задан'}")
    for warning in config.warnings():
        print(f"Внимание: {warning}")
    print("Настройки корректны.")

    log.info("Проверка настроек пройдена, версия %s, режим %s", __version__, config.mode)


if __name__ == "__main__":
    sys.exit(main())
