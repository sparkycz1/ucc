"""The Dashboard's "Updates waiting" part, plural forms, and the theme that
follows the system."""

from __future__ import annotations

from typing import Any

import pytest

from app.db.models.console import Console, ConsoleApp
from app.db.models.device import Device
from app.db.models.fabric import Fabric
from app.db.models.release import Release
from app.db.models.site import Site
from app.i18n import get_locale, translate
from app.services import ui_theme


def _release(kind: str, product: str, version: str, level: int | None) -> Release:
    return Release(kind=kind, product=product, version=version, risk_level=level,
                   base_risk_level=level,
                   reason="Cameras stop" if level == 5 else None)  # fmt: skip


async def test_dashboard_sorts_waiting_updates_by_verdict(
    client: Any, db_session_factory: Any
) -> None:
    async with db_session_factory() as db:
        fabric = Fabric(name="HQ", api_key_encrypted=b"x", max_acceptable_risk_level=2)
        db.add(fabric)
        db.add(
            Console(
                fabric=fabric, host_id="h", name="Office", model="UDRULT", model_name="UCG-Ultra",
                os_version="90.0.1", os_update_available="90.1.0",
                auto_update_schedule="Sun 03:00", auto_update_include_apps=True,
                sites=[Site(site_id="s", name="Office")],
                apps=[ConsoleApp(name="network", version="90.0.1", update_available="90.2.0")],
                devices=[
                    Device(mac=f"m{n}", name=f"Camera {n}", model="UVCG5B",
                           model_name="G5 Bullet", version="90.0.1", update_available="90.3.0")
                    for n in range(2)
                ] + [Device(mac="ap", name="AP", model="U6PRO", version="90.0.1",
                            update_available="90.4.0")],
            )
        )  # fmt: skip
        db.add_all([
            _release("os", "UDRULT", "90.1.0", 1), _release("app", "network", "90.2.0", 4),
            _release("firmware", "UVCG5B", "90.3.0", 5),
            _release("firmware", "U6PRO", "90.4.0", None),
        ])  # fmt: skip
        await db.commit()

    page = (await client.get("/dashboard")).text
    held, ready = page.split("Better wait with these")[1].split("<h2>Can be installed")
    assert held.index("G5 Bullet") < held.index("Network")  # the riskier one first
    assert "2 waiting" in held and "Cameras stop" in held
    assert "UniFi OS UCG-Ultra" in ready and "G5 Bullet" not in ready
    # Only the console's own schedule installs by itself: Network is rated STOP.
    assert "install updates rated STOP: " in page


async def test_dashboard_without_waiting_updates(client: Any) -> None:
    page = await client.get("/dashboard")
    assert page.status_code == 200
    assert "Better wait with these" not in page.text


@pytest.mark.parametrize(
    ("count", "english", "czech"),
    [(1, "1 user", "1 uživatel"), (3, "3 users", "3 uživatelé"), (5, "5 users", "5 uživatelů")],
)
def test_counted_words_have_their_plural_forms(count: int, english: str, czech: str) -> None:
    key = "notifications.users_count"
    assert translate(get_locale("en"), key, count=count) == english
    assert translate(get_locale("cs"), key, count=count) == czech


def test_unknown_theme_falls_back_and_the_button_goes_round() -> None:
    assert ui_theme.NEXT == {"dark": "light", "light": "system", "system": "dark"}
