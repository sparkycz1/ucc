"""Screenshots for the README and the wiki, taken from the real app with the
made-up data of `e2e/serve.py`, one PNG per page into `docs/screenshots/`:

    uv sync --group e2e
    uv run playwright install chromium
    uv run python -m e2e.screenshots
"""

from __future__ import annotations

import asyncio
import os
import threading
import time
from pathlib import Path

# First: `serve` sets the environment the app's settings need on import.
from e2e import serve  # isort: skip

import uvicorn
from playwright.sync_api import Browser, sync_playwright
from sqlalchemy import select

from app.db.models.fabric import Fabric
from app.db.models.release import Release
from app.main import app

PORT = 8769
BASE = f"http://127.0.0.1:{PORT}"
OUT = Path(__file__).resolve().parent.parent / "docs" / "screenshots"

# File name, path, theme, width, height the page is cut off at.
SHOTS = [
    ("dashboard", "/dashboard", "dark", 1280, 1160),
    ("dashboard-light", "/dashboard", "light", 1280, 1160),
    ("fabric", "/fabrics/{fabric}", "dark", 1280, 1000),
    ("assessments", "/assessments", "dark", 1280, 1000),
    ("release", "/releases/{release}", "dark", 1280, 900),
    ("releases", "/releases", "dark", 1280, 1000),
    ("scheduling", "/scheduling", "dark", 1280, 500),
    ("settings", "/settings", "dark", 1280, 900),
    ("phone-dashboard", "/dashboard", "dark", 390, 844),
    ("phone-fabric", "/fabrics/{fabric}", "dark", 390, 844),
]


async def _ids() -> dict[str, str]:
    async with serve.factory() as db:
        fabric = await db.scalar(select(Fabric).where(Fabric.name == "Offices"))
        release = await db.scalar(select(Release).where(Release.product == "network"))
        assert fabric is not None and release is not None
        return {"fabric": str(fabric.id), "release": str(release.id)}


def _shoot(browser: Browser, token: str, ids: dict[str, str]) -> None:
    for name, path, theme, width, height in SHOTS:
        context = browser.new_context(
            base_url=BASE,
            viewport={"width": width, "height": height},
            device_scale_factor=2,
        )
        context.add_cookies([
            {"name": "session", "value": token, "url": BASE},
            {"name": "theme", "value": theme, "url": BASE},
        ])
        page = context.new_page()
        page.goto(path.format(**ids), wait_until="networkidle")
        page.screenshot(path=OUT / f"{name}.png")
        context.close()


def main() -> None:
    OUT.mkdir(parents=True, exist_ok=True)
    token = asyncio.run(serve.seed())
    ids = asyncio.run(_ids())
    serve.prepare()
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=PORT, log_level="warning", lifespan="off")
    )
    thread = threading.Thread(target=server.run)
    thread.start()
    while not server.started:
        if not thread.is_alive():
            raise SystemExit(f"the app did not start: is port {PORT} in use?")
        time.sleep(0.1)
    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH"))
            _shoot(browser, token, ids)
            browser.close()
    finally:
        server.should_exit = True
        thread.join()


if __name__ == "__main__":
    main()
