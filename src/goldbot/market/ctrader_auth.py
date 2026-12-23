"""Доступ к cTrader: одноразовое разрешение в браузере и обновление токена.

Запрашивается только право просмотра (scope=accounts).
"""

from __future__ import annotations

import json
import logging
import os
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx

from goldbot.logs import mask_in_logs
from goldbot.market.types import FeedConnectionLost, FeedRejected

log = logging.getLogger(__name__)

GRANT_URL = "https://id.ctrader.com/my/settings/openapi/grantingaccess/"
TOKEN_URL = "https://openapi.ctrader.com/apps/token"  # noqa: S105
TOKEN_FILE = Path("data") / "ctrader_token.json"
_REFRESH_BEFORE = timedelta(days=7)


@dataclass(frozen=True, slots=True, repr=False)
class Token:
    access: str
    refresh: str
    expires_at: datetime

    def __repr__(self) -> str:
        return f"Token(expires_at={self.expires_at:%Y-%m-%d})"


def grant_link(client_id: str, redirect_uri: str) -> str:
    query = {"client_id": client_id, "redirect_uri": redirect_uri, "scope": "accounts"}
    return f"{GRANT_URL}?{urlencode({**query, 'product': 'web'})}"


def code_from(answer: str) -> str:
    """Код из адреса, на который браузер перешёл после разрешения."""
    answer = answer.strip()
    if "://" not in answer:
        return answer
    codes = parse_qs(urlsplit(answer).query).get("code")
    if not codes:
        raise FeedRejected("В адресе нет параметра code. Скопируйте адрес целиком.")
    return codes[0]


class TokenStore:
    def __init__(
        self,
        path: Path,
        client_id: str,
        client_secret: str,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._path = path
        self._client_id = client_id
        self._client_secret = client_secret
        self._transport = transport

    def exchange(self, code: str, redirect_uri: str) -> Token:
        return self._fetch(grant_type="authorization_code", code=code, redirect_uri=redirect_uri)

    def current(self) -> Token:
        """Действующий токен; заранее обновляет тот, что скоро истечёт."""
        token = self._load()
        now = datetime.now(UTC)
        if token.expires_at - now > _REFRESH_BEFORE:
            return token
        try:
            return self._fetch(grant_type="refresh_token", refresh_token=token.refresh)
        except FeedConnectionLost:
            if token.expires_at > now:
                log.warning("Не удалось обновить доступ к cTrader, пока действует прежний")
                return token
            raise

    def _load(self) -> Token:
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
            token = Token(raw["access"], raw["refresh"], datetime.fromisoformat(raw["expires_at"]))
        except FileNotFoundError:
            raise FeedRejected("Доступ к cTrader не выдан: python -m goldbot auth") from None
        except (ValueError, KeyError, TypeError):
            raise FeedRejected(
                f"Файл {self._path.name} повреждён, выполните: python -m goldbot auth"
            ) from None
        mask_in_logs(token.access, token.refresh)
        return token

    def _fetch(self, **params: str) -> Token:
        query = {**params, "client_id": self._client_id, "client_secret": self._client_secret}
        try:
            with httpx.Client(transport=self._transport, timeout=20) as client:
                response = client.get(TOKEN_URL, params=query)
                response.raise_for_status()
                data = response.json()
        # Текст ошибок httpx содержит адрес вместе с client_secret, поэтому from None.
        except httpx.HTTPStatusError as error:
            status = error.response.status_code
            if status < 500 and status != 429:
                raise FeedRejected(f"cTrader не выдал доступ: ответ {status}") from None
            raise FeedConnectionLost(f"Сервер доступа cTrader: ответ {status}") from None
        except (httpx.HTTPError, ValueError):
            raise FeedConnectionLost("Сервер доступа cTrader недоступен") from None
        if data.get("errorCode") or not data.get("accessToken") or not data.get("refreshToken"):
            reason = data.get("description") or data.get("errorCode") or "пустой ответ"
            raise FeedRejected(f"cTrader не выдал доступ: {reason}")
        lifetime = timedelta(seconds=int(data["expiresIn"]))
        token = Token(data["accessToken"], data["refreshToken"], datetime.now(UTC) + lifetime)
        mask_in_logs(token.access, token.refresh)
        self._save(token)
        return token

    def _save(self, token: Token) -> None:
        """Старый refresh-токен после обмена не годится, поэтому запись атомарная."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        partial = self._path.with_suffix(".part")
        partial.unlink(missing_ok=True)
        descriptor = os.open(partial, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            json.dump({**asdict(token), "expires_at": token.expires_at.isoformat()}, file)
        partial.replace(self._path)
