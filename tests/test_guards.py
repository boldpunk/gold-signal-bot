"""Запреты из ТЗ: бот не торгует, не обещает, секретов в git нет."""

from __future__ import annotations

import ast
import re
import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import REPO

SOURCES = sorted((REPO / "src").rglob("*.py"))

# Торговые методы и сообщения MetaTrader5, MetaApi, cTrader Open API и OANDA v20.
TRADING = re.compile(
    r"""
    order_?(send|check|create|modify|close|cancel|replace)
  | (create|modify|close|cancel|replace|amend|place|submit|execute|send)_?\w*?
    (order|position|trade|deal)s?(_|$|by|partially|req)
  | (market|limit|stop)_?order
  | ProtoOA(New|Amend|Cancel|Close)\w*(Order|Position)\w*
  | trade_?(action|request|transaction)
  | /(orders|trades|positions)\b
  | /trade\b
    """,
    re.IGNORECASE | re.VERBOSE,
)

PROMISES = re.compile(r"гаранти|\bточно\b|\b100\s?%|без\s?риск|беспроигрышн", re.IGNORECASE)

SECRET = re.compile(
    r"\d{6,12}:[A-Za-z0-9_-]{30,}"
    r"|sk-ant-[A-Za-z0-9_-]{8,}"
    r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|hc-ping\.com/[0-9a-f-]{36}"
    r"|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}"
)


def names_and_strings(tree: ast.AST) -> Iterator[tuple[int, str]]:
    """Имена и строки: строки нужны, чтобы поймать getattr(api, "order_send") и URL."""
    for node in ast.walk(tree):
        match node:
            case ast.Attribute(attr=name) | ast.Name(id=name):
                yield node.lineno, name
            case ast.FunctionDef(name=name) | ast.AsyncFunctionDef(name=name):
                yield node.lineno, name
            case ast.alias(name=name):
                yield node.lineno, name
            case ast.Constant(value=str(text)):
                yield node.lineno, text


def git(*args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=REPO, check=True, capture_output=True, encoding="utf-8"
    ).stdout


def test_sources_are_found() -> None:
    assert len(SOURCES) > 5


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.relative_to(REPO).as_posix())
def test_code_never_touches_trading_methods(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    found = [f"{line}: {text}" for line, text in names_and_strings(tree) if TRADING.search(text)]
    assert found == []


@pytest.mark.parametrize(
    "code",
    [
        "mt5.order_send(request)",
        "getattr(mt5, 'order_send')(request)",
        "await connection.create_market_buy_order('XAUUSDm', 0.01)",
        "await connection.close_position('1')",
        "await connection.close_positions_by_symbol('XAUUSDm')",
        "await connection.modify_position('1')",
        "await connection.cancel_order('1')",
        "client.send(ProtoOANewOrderReq())",
        "client.send(ProtoOAClosePositionReq())",
        "http.post(f'/v3/accounts/{account}/orders')",
        "http.post(f'/users/current/accounts/{account}/trade')",
        "from oandapyV20.endpoints.orders import OrderCreate",
    ],
)
def test_trading_guard_catches_real_calls(code: str) -> None:
    assert any(TRADING.search(text) for _, text in names_and_strings(ast.parse(code)))


@pytest.mark.parametrize(
    "code",
    [
        "await feed.subscribe_quotes('XAUUSDm')",
        "await connection.get_historical_candles('XAUUSDm', '5m')",
        "client.send(ProtoOASubscribeSpotsReq())",
        "await bot.send_message(chat_id, text)",
        "candle.close",
    ],
)
def test_trading_guard_allows_market_data(code: str) -> None:
    assert not any(TRADING.search(text) for _, text in names_and_strings(ast.parse(code)))


@pytest.mark.parametrize("path", SOURCES, ids=lambda p: p.relative_to(REPO).as_posix())
def test_texts_make_no_promises(path: Path) -> None:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    texts = [
        f"{node.lineno}: {node.value}"
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and PROMISES.search(node.value)
    ]
    assert texts == []


def test_no_secrets_in_git() -> None:
    # Вместе с ещё не добавленными файлами: ловим секрет до коммита, а не после.
    names = git("ls-files", "-z", "--cached", "--others", "--exclude-standard").split("\0")
    leaks = []
    for name in filter(None, names):
        path = REPO / name
        if path.is_file() and SECRET.search(path.read_text(encoding="utf-8", errors="ignore")):
            leaks.append(name)
    assert leaks == []


def test_personal_files_are_ignored_by_git() -> None:
    private = [".env", ".env.local", "config.local.yaml", "data/bot.db", "logs/goldbot.log"]
    assert git("check-ignore", *private).split() == private
    tracked = git("ls-files").splitlines()
    assert not set(tracked) & {".env", "config.local.yaml"}


def test_env_example_is_not_ignored() -> None:
    result = subprocess.run(
        ["git", "check-ignore", "-q", ".env.example"], cwd=REPO, check=False, capture_output=True
    )
    assert result.returncode == 1
