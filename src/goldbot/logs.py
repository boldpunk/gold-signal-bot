"""Логи: консоль и файл с ротацией, время в UTC, секреты замаскированы."""

from __future__ import annotations

import logging
import re
import sys
import time
from collections.abc import Iterable
from logging.handlers import RotatingFileHandler
from pathlib import Path

from goldbot.config import LoggingConfig

LOG_FILE = "goldbot.log"
MASK = "***"

# Ловят ключи, которых нет в .env: например, старый токен в чужом сообщении об ошибке.
_SECRET_PATTERNS = (
    re.compile(r"\b\d{6,12}:[A-Za-z0-9_-]{30,}"),  # токен бота; в URL стоит сразу после «bot»
    re.compile(r"(?<=bot)\d{6,12}:[A-Za-z0-9_-]{30,}"),
    re.compile(r"sk-ant-[A-Za-z0-9_-]{8,}"),
    re.compile(r"(?i)(?<=bearer )[A-Za-z0-9._~+/=-]{8,}"),
)

# Эти библиотеки пишут в INFO полный URL запроса, а в URL Telegram лежит токен.
_CHATTY_LOGGERS = ("httpx", "httpx2", "httpcore", "aiohttp", "websockets")


class RedactingFormatter(logging.Formatter):
    """Маскирует готовую строку целиком, поэтому закрывает и аргументы, и трассировку."""

    def __init__(self, secrets: Iterable[str]) -> None:
        super().__init__(
            fmt="%(asctime)s.%(msecs)03dZ %(levelname)-7s %(name)s: %(message)s",
            datefmt="%Y-%m-%dT%H:%M:%S",
        )
        self.converter = time.gmtime
        # Длинные первыми: иначе короткий секрет внутри длинного оставит его хвост.
        self._secrets = sorted({s for s in secrets if s}, key=len, reverse=True)

    def format(self, record: logging.LogRecord) -> str:
        text = super().format(record)
        for secret in self._secrets:
            text = text.replace(secret, MASK)
        for pattern in _SECRET_PATTERNS:
            text = pattern.sub(MASK, text)
        return text


def setup_logging(config: LoggingConfig, root: Path, secrets: Iterable[str]) -> Path:
    """Настраивает корневой логгер и возвращает путь к файлу. Повторный вызов безопасен."""
    directory = root / config.directory
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / LOG_FILE

    formatter = RedactingFormatter(secrets)
    file_handler = RotatingFileHandler(
        path,
        maxBytes=config.max_megabytes * 1024 * 1024,
        backupCount=config.backups,
        encoding="utf-8",
    )
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr), file_handler]

    logger = logging.getLogger()
    for old in logger.handlers[:]:
        logger.removeHandler(old)
        old.close()
    for handler in handlers:
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    logger.setLevel(config.level)
    for name in _CHATTY_LOGGERS:
        logging.getLogger(name).setLevel(logging.WARNING)
    return path
