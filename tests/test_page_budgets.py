"""How many queries each page may make with 60 consoles and 1,200 devices.

Nothing here measures time, which differs from one CI runner to the next.
A page over its budget most likely asks the database once per console,
device or release. Raise a budget only when the page has to read more. A
new page over many consoles or devices belongs here too.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import event

from app.core.security import encrypt_secret
from app.db.models.console import Console
from app.db.models.device import Device
from app.db.models.fabric import Fabric
from app.db.models.site import Site

CONSOLES = 60
DEVICES_EACH = 20

# About a third above what each page needed when it was measured.
BUDGETS: dict[str, int] = {
    "/dashboard": 22,
    "/fabrics": 12,
    "/fabrics/{fabric_id}": 20,
    "/fabrics/{fabric_id}/inventory-panel": 19,
    "/fabrics/{fabric_id}/edit": 11,
    "/releases": 23,
    "/scheduling": 10,
    "/scheduling/new": 12,
    "/notifications": 10,
    "/notifications/rules/new": 16,
    "/users": 15,
    "/audit": 10,
}


@contextmanager
def _counting(db_session_factory: Any) -> Iterator[list[str]]:
    engine = db_session_factory.kw["bind"].sync_engine
    statements: list[str] = []

    def count(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        yield statements
    finally:
        event.remove(engine, "before_cursor_execute", count)


async def _seed(db_session_factory: Any) -> str:
    async with db_session_factory() as db:
        fabric = Fabric(name="HQ", api_key_encrypted=encrypt_secret("k"))
        db.add(fabric)
        for number in range(CONSOLES):
            db.add(
                Console(
                    fabric=fabric,
                    host_id=f"host-{number}",
                    name=f"Console {number}",
                    model="UDRULT",
                    os_version="4.0.1",
                    os_update_available="4.1.0",
                    sites=[Site(site_id=f"site-{number}", name=f"Site {number}")],
                    devices=[
                        Device(
                            mac=f"{number:02x}{n:04x}",
                            name=f"AP {n}",
                            model=f"U{n % 8}",
                            version="6.0.1",
                            update_available=f"6.{n % 5 + 1}.0",
                        )
                        for n in range(DEVICES_EACH)
                    ],
                )
            )
        await db.commit()
        return str(fabric.id)


async def test_pages_stay_light_with_many_consoles(client: Any, db_session_factory: Any) -> None:
    fabric_id = await _seed(db_session_factory)
    over: list[str] = []
    for path, budget in BUDGETS.items():
        with _counting(db_session_factory) as statements:
            response = await client.get(path.format(fabric_id=fabric_id))
        assert response.status_code == 200, path
        if len(statements) > budget:
            over.append(f"{path}: {len(statements)} queries, the budget is {budget}")
    assert not over, "\n".join(over)
