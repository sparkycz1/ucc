"""The live-updates WebSocket's Origin check (`app.web.routes.live_ws`)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from app.web.routes import live_ws


def _ws(headers: dict[str, str]) -> Any:
    return SimpleNamespace(headers=headers)


@pytest.mark.parametrize(
    ("origin", "host"),
    [
        ("https://ucc.example.com", "ucc.example.com"),
        ("https://ucc.example.com:8443", "ucc.example.com"),  # nginx `Host $host` drops the port
        ("http://localhost:8080", "localhost:8080"),
        ("https://UCC.example.com", "ucc.example.com"),
        ("http://[::1]:8080", "[::1]:8080"),
    ],
)
def test_same_host_origin_is_accepted(origin: str, host: str) -> None:
    assert live_ws._same_origin_host(_ws({"origin": origin, "host": host}))


@pytest.mark.parametrize(
    "origin",
    ["https://evil.example", "https://ucc.example.com.evil.example", "null", "not a url"],
)
def test_foreign_origin_is_refused(origin: str) -> None:
    assert not live_ws._same_origin_host(_ws({"origin": origin, "host": "ucc.example.com"}))


def test_no_origin_header_is_not_a_browser_and_falls_through_to_the_cookie_check() -> None:
    assert live_ws._same_origin_host(_ws({"host": "ucc.example.com"}))


async def test_cross_origin_handshake_is_closed_before_any_session_lookup() -> None:
    closed: dict[str, Any] = {}

    async def _close(code: int, reason: str) -> None:
        closed.update(code=code, reason=reason)

    websocket = SimpleNamespace(
        headers={"origin": "https://evil.example", "host": "ucc.example.com"},
        cookies={},
        close=_close,
    )
    assert await live_ws._authenticate(websocket, fabric_id=None) is None  # type: ignore[arg-type]
    assert closed["code"] == live_ws._POLICY_VIOLATION
    assert "Cross-origin" in closed["reason"]
