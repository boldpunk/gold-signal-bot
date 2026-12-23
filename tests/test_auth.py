from __future__ import annotations

import json
import logging
import os
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from goldbot.config import load_config
from goldbot.logs import setup_logging
from goldbot.market.ctrader_auth import TokenStore, code_from, grant_link
from goldbot.market.types import FeedConnectionLost, FeedRejected

Handler = Callable[[httpx.Request], httpx.Response]
GOOD = {"accessToken": "new-access", "refreshToken": "new-refresh", "expiresIn": 2628000}


def store(path: Path, handler: Handler) -> TokenStore:
    return TokenStore(path, "client", "top-secret", httpx.MockTransport(handler))


def save(path: Path, days_left: float) -> None:
    expires = datetime.now(UTC) + timedelta(days=days_left)
    path.write_text(
        json.dumps({"access": "old", "refresh": "old-r", "expires_at": expires.isoformat()}),
        encoding="utf-8",
    )


def fail(request: httpx.Request) -> httpx.Response:
    raise AssertionError("запроса быть не должно")


def test_link_asks_for_view_only() -> None:
    query = parse_qs(urlsplit(grant_link("id_1", "http://localhost:8080/")).query)
    assert query["scope"] == ["accounts"]
    assert query["redirect_uri"] == ["http://localhost:8080/"]


def test_code_is_taken_from_address() -> None:
    assert code_from(" http://localhost:8080/?code=abc%2Fd&x=1 ") == "abc/d"
    assert code_from("abc") == "abc"
    with pytest.raises(FeedRejected, match="code"):
        code_from("http://localhost:8080/?error=denied")


def test_exchange_saves_token(tmp_path: Path) -> None:
    path = tmp_path / "data" / "token.json"
    asked = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        return httpx.Response(200, json=GOOD)

    token = store(path, handler).exchange("code-1", "http://localhost:8080/")
    assert asked[0]["grant_type"] == "authorization_code"
    assert "new-access" not in repr(token)
    assert store(path, fail).current() == token
    if os.name == "posix":
        assert path.stat().st_mode & 0o077 == 0


def test_token_is_refreshed_in_advance(tmp_path: Path) -> None:
    path = tmp_path / "token.json"
    save(path, days_left=6)
    token = store(path, lambda _: httpx.Response(200, json=GOOD)).current()
    assert token.access == "new-access"
    assert json.loads(path.read_text(encoding="utf-8"))["refresh"] == "new-refresh"


def test_old_token_survives_refresh_outage(tmp_path: Path) -> None:
    path = tmp_path / "token.json"
    save(path, days_left=6)
    assert store(path, lambda _: httpx.Response(503)).current().access == "old"
    save(path, days_left=-1)
    with pytest.raises(FeedConnectionLost):
        store(path, lambda _: httpx.Response(503)).current()


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(400),
        httpx.Response(200, json={"errorCode": "ACCESS_DENIED", "description": "Access denied"}),
        httpx.Response(200, json={}),
    ],
)
def test_refusal_asks_user_and_hides_secret(tmp_path: Path, response: httpx.Response) -> None:
    with pytest.raises(FeedRejected) as caught:
        store(tmp_path / "t.json", lambda _: response).exchange("code-1", "http://x/")
    assert "top-secret" not in str(caught.value)
    assert caught.value.__suppress_context__ or caught.value.__context__ is None


def test_missing_or_broken_file(tmp_path: Path) -> None:
    path = tmp_path / "token.json"
    with pytest.raises(FeedRejected, match="goldbot auth"):
        store(path, fail).current()
    path.write_text("{", encoding="utf-8")
    with pytest.raises(FeedRejected, match="повреждён"):
        store(path, fail).current()


def test_new_tokens_are_masked_in_logs(root: Path) -> None:
    log_file = setup_logging(load_config(root).logging, root, [])
    store(root / "t.json", lambda _: httpx.Response(200, json=GOOD)).exchange("c", "http://x/")
    logging.getLogger("test").info("ответ new-access и new-refresh")
    assert "ответ *** и ***" in log_file.read_text(encoding="utf-8")
