"""Секреты из .env или переменных окружения.

Значения хранятся в SecretStr, поэтому случайный print или лог покажет звёздочки.
"""

from __future__ import annotations

from pathlib import Path

from pydantic import SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from goldbot.config import ConfigError

ENV_FILE = ".env"


class Secrets(BaseSettings):
    model_config = SettingsConfigDict(env_file_encoding="utf-8-sig", extra="ignore", frozen=True)

    telegram_token: SecretStr | None = None
    chat_id: SecretStr | None = None
    anthropic_api_key: SecretStr | None = None
    ctrader_client_id: SecretStr | None = None
    ctrader_client_secret: SecretStr | None = None
    ctrader_account_id: SecretStr | None = None
    healthcheck_url: SecretStr | None = None

    @field_validator("*", mode="after")
    @classmethod
    def _blank_is_unset(cls, value: SecretStr | None) -> SecretStr | None:
        if value is None or not value.get_secret_value().strip():
            return None
        return SecretStr(value.get_secret_value().strip())

    @field_validator("chat_id", "ctrader_account_id", mode="after")
    @classmethod
    def _numeric_id(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and not value.get_secret_value().removeprefix("-").isdecimal():
            raise ValueError("ожидалось число")
        return value

    def values(self) -> list[str]:
        """Сами значения: нужны только для маскировки в логах."""
        return [secret.get_secret_value() for _, secret in self if secret is not None]

    def status(self) -> dict[str, bool]:
        """Какие секреты заданы, без значений."""
        return {name.upper(): secret is not None for name, secret in self}


def load_secrets(root: Path) -> Secrets:
    try:
        return Secrets(_env_file=root / ENV_FILE)
    except ValidationError as error:
        # Текст pydantic содержит введённое значение, поэтому показываем только имена.
        names = ", ".join(sorted({str(item["loc"][0]).upper() for item in error.errors()}))
        raise ConfigError(f"Неверное значение в {ENV_FILE}: {names}") from None
