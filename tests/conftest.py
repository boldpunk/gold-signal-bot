from __future__ import annotations

import logging
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest

from goldbot.secrets import Secrets

REPO = Path(__file__).resolve().parent.parent


@pytest.fixture(autouse=True)
def _no_real_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Настоящие ключи с машины разработчика не должны попадать в тесты."""
    for name in Secrets.model_fields:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.upper(), raising=False)


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """Закрывает файлы логов: в Windows открытый файл нельзя удалить."""
    logger = logging.getLogger()
    handlers, level = logger.handlers[:], logger.level
    yield
    for handler in logger.handlers[:]:
        if handler not in handlers:
            logger.removeHandler(handler)
            handler.close()
    logger.handlers[:] = handlers
    logger.setLevel(level)


@pytest.fixture
def root(tmp_path: Path) -> Path:
    """Папка с настоящим config.yaml проекта и без личных файлов."""
    shutil.copy(REPO / "config.yaml", tmp_path)
    return tmp_path
