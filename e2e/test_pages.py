"""Every main page in a real browser, under the real Content Security Policy.

A CSP violation, a script error or a missing static file is invisible to
the Python tests: the route returns 200 while a real browser shows a dead
widget. This opens each page in Chromium, fails on anything the console
reports as an error and on a page wider than the screen, then tries what
only works when the page's scripts ran.

Runs in CI (the `browser` job), not in the default `pytest` run:

    uv sync --group e2e
    uv run playwright install chromium
    uv run pytest e2e
"""

from __future__ import annotations

import contextlib
import os
import re
import socket
import subprocess
import sys
import time
from collections.abc import Iterator
from typing import Any

import pytest

playwright_api = pytest.importorskip("playwright.sync_api")

PAGES = [
    "/dashboard",
    "/fabrics",
    "/fabrics/new",
    "/releases",
    "/assessments",
    "/assessments?all=1",
    "/scheduling",
    "/scheduling/new",
    "/notifications",
    "/notifications/history",
    "/notifications/rules/new",
    "/ai",
    "/users",
    "/users/new",
    "/roles",
    "/audit",
    "/status",
    "/settings",
    "/account",
]
# Links on a list that lead to one item's own page.
DETAILS = [("/fabrics", "/fabrics/"), ("/assessments", "/releases/")]
SIZES = [(320, 700), (768, 1024), (1280, 800), (2560, 1440)]

# Live updates need Redis pub/sub, which this run does not have: the socket
# is refused and the page falls back to polling, by design.
_EXPECTED_NOISE = ("/live/ws",)


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@pytest.fixture(scope="session")
def server() -> Iterator[tuple[str, str]]:
    """The app from `e2e/serve.py`: its base URL and a session token."""
    port = _free_port()
    process = subprocess.Popen(  # noqa: S603 - our own module, fixed arguments
        [sys.executable, "-m", "e2e.serve", str(port)],
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        token = ""
        for line in process.stdout:
            if line.startswith("SESSION_TOKEN="):
                token = line.strip().removeprefix("SESSION_TOKEN=")
                break
        assert token, "e2e.serve exited before printing a session token"
        base = f"http://127.0.0.1:{port}"
        _wait_until_up(port)
        yield base, token
    finally:
        process.terminate()
        process.wait(timeout=10)


def _wait_until_up(port: int) -> None:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=1):
                return
        except OSError:
            time.sleep(0.2)
    raise AssertionError("the app did not start listening in time")


@pytest.fixture(scope="session")
def browser() -> Iterator[Any]:
    with playwright_api.sync_playwright() as playwright:
        chromium = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
        yield chromium
        chromium.close()


@pytest.fixture
def page(server: tuple[str, str], browser: Any) -> Iterator[Any]:
    """A signed-in page that collects everything the console calls an error."""
    base, token = server
    context = browser.new_context(base_url=base)
    context.add_cookies([{"name": "session", "value": token, "url": base}])
    page = context.new_page()
    page.problems = []

    def on_console(message: Any) -> None:
        text = f"{message.text} ({message.location.get('url', '')})"
        if message.type == "error" and not any(noise in text for noise in _EXPECTED_NOISE):
            page.problems.append(text)

    page.on("console", on_console)
    page.on("pageerror", lambda error: page.problems.append(f"uncaught: {error}"))
    yield page
    context.close()


def _open(page: Any, path: str) -> None:
    response = page.goto(path, wait_until="load")
    assert response is not None and response.status == 200, path
    # Panels that load themselves swap after the load event.
    with contextlib.suppress(playwright_api.TimeoutError):
        page.wait_for_load_state("networkidle", timeout=5000)
    assert page.problems == [], path


def _detail(page: Any, list_path: str, prefix: str) -> str:
    _open(page, list_path)
    for link in page.locator("main a[href]").all():
        href = str(link.get_attribute("href"))
        if re.fullmatch(prefix + "[0-9a-f-]{36}", href):
            return href
    raise AssertionError(f"no link to a single {prefix} item on {list_path}")


def _check_every_size(page: Any, path: str) -> None:
    _open(page, path)
    for width, height in SIZES:
        page.set_viewport_size({"width": width, "height": height})
        overflow = page.evaluate(
            "document.documentElement.scrollWidth - document.documentElement.clientWidth"
        )
        assert overflow <= 0, f"{path} is {overflow} px too wide at {width} px"


@pytest.mark.parametrize("path", PAGES)
def test_page_loads_and_fits_every_screen(page: Any, path: str) -> None:
    _check_every_size(page, path)


@pytest.mark.parametrize(("list_path", "prefix"), DETAILS)
def test_detail_page_loads_and_fits_every_screen(page: Any, list_path: str, prefix: str) -> None:
    _check_every_size(page, _detail(page, list_path, prefix))


def test_theme_button_goes_round(page: Any) -> None:
    _open(page, "/dashboard")
    seen = []
    for _ in range(3):
        seen.append(page.evaluate("document.documentElement.dataset.theme"))
        page.locator(".theme-toggle").click()
        page.wait_for_load_state("load")
    assert seen == ["dark", "light", "system"]


def test_bulk_actions_show_once_a_user_is_ticked(page: Any) -> None:
    _open(page, "/users")
    button = page.locator('[formaction="/users/bulk/sign-out"]')
    assert not button.is_visible()
    page.locator('input[name="user_ids"]').first.check()
    assert button.is_visible()


def test_table_becomes_cards_on_a_phone(page: Any) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    _open(page, _detail(page, "/fabrics", "/fabrics/"))
    assert page.locator(".table-cards td[data-label]").first.is_visible()


def test_menu_opens_on_a_phone(page: Any) -> None:
    page.set_viewport_size({"width": 390, "height": 844})
    _open(page, "/dashboard")
    link = page.locator('.sidebar a[href="/fabrics"]')
    assert link.bounding_box()["x"] < 0 or not link.is_visible()
    page.locator(".nav-toggle-label").click()
    page.wait_for_timeout(400)
    assert link.bounding_box()["x"] >= 0
