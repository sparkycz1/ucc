"""The app with a small, fixed set of made-up data, for the browser smoke
test (`e2e/test_pages.py`), the screenshots (`e2e/screenshots.py`) and for
looking at a change by hand. It runs the real FastAPI application on an
in-memory SQLite database, so it needs no Postgres, Redis or Celery.

    uv run python -m e2e.serve [port]

Prints `SESSION_TOKEN=<token>` (an all-permissions session for the
`session` cookie), then serves on 127.0.0.1.

Every site, address, version and problem below is invented. The versions
start at 90 so that nobody takes a rating here for one of a real release.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncGenerator
from datetime import UTC, datetime, timedelta
from typing import Any

os.environ.setdefault("SECRET_KEY", "e2e-only-secret-key-not-for-real-use-0000000000")
os.environ.setdefault("ENCRYPTION_KEY", "IYH8EiMlmjkDacPXmvWQgDjTojLMD6GDwD8STyL1x0Y=")
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://e2e:e2e@localhost/e2e")
os.environ.setdefault("REDIS_URL", "redis://localhost:6379/0")
os.environ.setdefault("POSTGRES_PASSWORD", "e2e")
os.environ.setdefault("REDIS_PASSWORD", "e2e")

import uvicorn
from celery import Task
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import StaticPool

from app.auth.sessions import create_session
from app.core.app_settings import get_or_create_app_settings
from app.core.security import encrypt_secret
from app.db.base import Base
from app.db.models.ai_model import AiModel
from app.db.models.ai_provider import AiProviderConfig, AiProviderKind
from app.db.models.audit_log import AuditLogEntry, AuditOutcome
from app.db.models.console import Console, ConsoleApp
from app.db.models.device import Device
from app.db.models.fabric import Fabric
from app.db.models.notification_rule import NotificationEventType, NotificationRule
from app.db.models.release import LatestRelease, Release
from app.db.models.role import Permission, Role, RolePermission
from app.db.models.scheduled_task import ScheduledTask, ScheduleTargetType
from app.db.models.site import Site
from app.db.models.user import AuthProvider, User
from app.db.session import get_db
from app.main import app
from tests.conftest import FakeAsyncResult, FakeRedis

DEFAULT_PORT = 8766

engine = create_async_engine(
    "sqlite+aiosqlite:///:memory:",
    connect_args={"check_same_thread": False},
    poolclass=StaticPool,
)
factory = async_sessionmaker(engine, expire_on_commit=False)

# kind, product, version, level, reason, problems, stage
RELEASES: list[tuple[str, str, str, int | None, str | None, list[tuple[str, int]], str]] = [
    ("os", "UDMPROMAX", "95.1.12", 2, "Slow first start after the update", [
        ("First start takes up to ten minutes", 2)], "GA"),
    ("os", "UDRULT", "95.1.12", 2, "Slow first start after the update", [
        ("First start takes up to ten minutes", 2)], "GA"),
    ("app", "network", "90.4.57", 4, "VLAN rules lost, clients drop", [
        ("Firewall rules between VLANs are dropped", 4),
        ("Wi-Fi clients disconnect every few minutes", 3)], "GA"),
    ("app", "protect", "91.0.40", 1, None, [], "GA"),
    ("firmware", "U7PRO", "90.2.8", 3, "Lower 6 GHz throughput", [
        ("6 GHz throughput drops on wide channels", 3)], "GA"),
    ("firmware", "USPM24P", "90.7.3", 1, None, [], "GA"),
    ("firmware", "UVCG5B", "92.3.1", 5, "Cameras stop recording", [
        ("Cameras go offline after a night", 5)], "RC"),
    ("firmware", "U6PRO", "90.2.8", None, None, [], "GA"),
]

# name, model code, model name, online, network update, [devices]
SITES: list[tuple[str, str, str, bool, list[tuple[str, str, str, bool, bool]]]] = [
    ("Prague office", "UDMPROMAX", "UDM-Pro-Max", True, [
        ("Lobby AP", "U7PRO", "U7-Pro", True, True),
        ("Meeting room AP", "U7PRO", "U7-Pro", True, True),
        ("Open space AP", "U6PRO", "U6-Pro", True, True),
        ("Rack switch", "USPM24P", "USW-Pro-Max-24-PoE", True, True),
        ("Front door camera", "UVCG5B", "G5 Bullet", True, True),
        ("Garage camera", "UVCG5B", "G5 Bullet", True, True),
    ]),
    ("Brno warehouse", "UDRULT", "UCG-Ultra", True, [
        ("Hall A AP", "U7PRO", "U7-Pro", True, True),
        ("Hall B AP", "U7PRO", "U7-Pro", False, False),
        ("Loading dock switch", "USPM24P", "USW-Pro-Max-24-PoE", True, False),
    ]),
    ("Ostrava shop", "UDRULT", "UCG-Ultra", True, [
        ("Shop floor AP", "U6PRO", "U6-Pro", True, False),
        ("Till switch", "USPM24P", "USW-Pro-Max-24-PoE", True, True),
    ]),
]
INSTALLED = {
    "UDMPROMAX": "94.3.6", "UDRULT": "94.3.6", "network": "90.3.61", "protect": "90.9.75",
    "U7PRO": "90.1.4", "U6PRO": "90.1.4", "USPM24P": "90.6.9", "UVCG5B": "92.1.0",
}
# The product lines as community.ui.com names them.
TITLES = {
    "UDMPROMAX": "UniFi OS - Dream Machines", "UDRULT": "UniFi OS - Cloud Gateways",
    "network": "UniFi Network Application", "protect": "UniFi Protect Application",
    "U7PRO": "UniFi 7 Access Points", "U6PRO": "UniFi 6 Access Points",
    "USPM24P": "UniFi Switches", "UVCG5B": "UniFi Protect Cameras",
}
OFFERED = {product: version for _kind, product, version, *_rest in RELEASES}


def _fake_apply_async(
    self: Task, args: Any = None, kwargs: Any = None, **options: Any
) -> FakeAsyncResult:
    """No worker here: a task a route waits for "succeeds" at once."""
    return FakeAsyncResult(self.name, {"ok": True})


def _add_fabrics(db: AsyncSession, now: datetime) -> list[Fabric]:
    fabrics = [
        Fabric(
            name="Offices",
            description="Every site the internal IT team looks after.",
            api_key_encrypted=encrypt_secret("e2e"),
            max_acceptable_risk_level=2,
            last_sync_at=now - timedelta(minutes=4),
        ),
        Fabric(
            name="Customer: Blue Harbour",
            api_key_encrypted=encrypt_secret("e2e"),
            last_sync_at=now - timedelta(minutes=4),
        ),
    ]
    db.add_all(fabrics)
    for number, (name, model, model_name, online, devices) in enumerate(SITES):
        site = Site(site_id=f"site-{number}", name=name)
        db.add(
            Console(
                fabric=fabrics[0] if number < 2 else fabrics[1],
                host_id=f"host-{number}",
                name=name,
                model=model,
                model_name=model_name,
                ip_address=f"192.0.2.{number + 10}",
                is_online=online,
                os_version=INSTALLED[model],
                os_update_available=OFFERED[model],
                auto_update_schedule="Sun 03:00" if number == 1 else None,
                auto_update_include_apps=True if number == 1 else None,
                sites=[site],
                apps=[
                    ConsoleApp(
                        name=key, version=INSTALLED[key],
                        update_available=OFFERED[key] if number != 2 else None,
                    )
                    for key in (("network", "protect") if number == 0 else ("network",))
                ],
                devices=[
                    Device(
                        site=site,
                        mac=f"02:00:00:00:{number:02x}:{n:02x}",
                        name=device,
                        model=code,
                        model_name=code_name,
                        is_online=device_online,
                        version=INSTALLED[code] if pending else OFFERED[code],
                        update_available=OFFERED[code] if pending else None,
                    )
                    for n, (device, code, code_name, device_online, pending) in enumerate(devices)
                ],
            )
        )
    return fabrics


def _add_releases(db: AsyncSession, now: datetime) -> None:
    for kind, product, version, *_rest in RELEASES:
        db.add(LatestRelease(kind=kind, product=product, version=version,
                             current_version=INSTALLED[product],
                             title=TITLES[product], checked_at=now))
    for days, (kind, product, version, level, reason, problems, stage) in enumerate(RELEASES, 2):
        db.add(
            Release(
                kind=kind,
                product=product,
                version=version,
                title=TITLES[product],
                community_release_id=f"e2e-{product}",
                stage=stage,
                published_at=now - timedelta(days=days),
                community_url="https://community.ui.com/releases",
                risk_level=level,
                base_risk_level=level,
                reason=reason,
                summary=(
                    "Most people report a clean update."
                    if level and level < 3
                    else "Several independent reports describe the same problem."
                ) if level else None,
                issues=[
                    {"title": title, "detail": "Reported by several people.",
                     "severity": severity, "affects": []}
                    for title, severity in problems
                ],
                sources=[
                    {"kind": "community", "url": "https://community.ui.com/releases",
                     "title": "Release post"},
                    {"kind": "reddit", "url": "https://www.reddit.com/r/Ubiquiti/",
                     "title": "Discussion"},
                ] if level else [],
                assessed_at=now - timedelta(hours=days) if level else None,
                assessed_by_model="anthropic/example-model" if level else None,
            )
        )


async def _add_ai_model(db: AsyncSession) -> None:
    provider = AiProviderConfig(
        kind=AiProviderKind.ANTHROPIC, enabled=True, api_key_encrypted=encrypt_secret("e2e")
    )
    db.add(provider)
    await db.flush()
    model = AiModel(provider_id=provider.id, model_id="example-model", enabled=True)
    db.add(model)
    await db.flush()
    (await get_or_create_app_settings(db)).release_assessment_model_id = model.id


async def seed() -> str:
    """Create the schema and the sample data; returns a session token."""
    now = datetime.now(UTC).replace(microsecond=0)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with factory() as db:
        admin = Role(name="Administrator", description="Full access.")
        admin.permission_grants = [RolePermission(permission=p) for p in Permission]
        viewer = Role(name="Viewer", description="Looks, never changes.")
        viewer.permission_grants = [RolePermission(permission=Permission.FABRIC_VIEW)]
        user = User(
            username="admin", auth_provider=AuthProvider.LOCAL, is_active=True, role=admin
        )
        db.add_all([
            admin, viewer, user,
            User(username="helpdesk", auth_provider=AuthProvider.LOCAL, is_active=True,
                 role=viewer),
        ])
        fabrics = _add_fabrics(db, now)
        _add_releases(db, now)
        await _add_ai_model(db)
        await db.flush()
        db.add_all([
            ScheduledTask(
                name="Nightly inventory sync", action="sync_inventory",
                target_type=ScheduleTargetType.ALL_FABRICS, cron_expression="0 2 * * *",
                next_run_at=now + timedelta(hours=9), last_run_at=now - timedelta(hours=15),
                last_run_summary="2 Fabrics synced",
            ),
            ScheduledTask(
                name="Weekly re-rating", action="assess_releases",
                target_type=ScheduleTargetType.FABRIC, target_fabric_id=fabrics[0].id,
                cron_expression="30 5 * * 1", next_run_at=now + timedelta(days=3),
            ),
            NotificationRule(
                name="Risky updates to the network team",
                event_types=[
                    NotificationEventType.UPDATE_BLOCKED, NotificationEventType.INSTALLED_AT_RISK,
                ],
                users=[user],
            ),
        ])
        db.add_all(
            AuditLogEntry(
                created_at=now - timedelta(minutes=minutes), actor=actor, action=action,
                outcome=outcome, summary=summary,
            )
            for minutes, actor, action, outcome, summary in (
                (6, "admin", "user.login", AuditOutcome.SUCCESS, '"admin" logged in'),
                (52, "admin", "fabric.update", AuditOutcome.SUCCESS, 'Updated Fabric "Offices"'),
                (190, "helpdesk", "user.login", AuditOutcome.DENIED,
                 'Failed login attempt for "helpdesk"'),
                (1500, "admin", "fabric.create", AuditOutcome.SUCCESS,
                 'Added Fabric "Customer: Blue Harbour"'),
            )
        )
        _session, token = await create_session(
            db, user, ip_address="127.0.0.1", user_agent="e2e"
        )
        await db.commit()
    return token


async def _get_db() -> AsyncGenerator[AsyncSession]:
    async with factory() as session:
        yield session


def prepare() -> None:
    """Point the app at the sample database, with no Redis and no worker."""
    Task.apply_async = _fake_apply_async
    app.dependency_overrides[get_db] = _get_db
    app.state.redis = FakeRedis()
    app.state.db_session_factory = factory


def main() -> None:
    port = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_PORT
    token = asyncio.run(seed())
    prepare()
    print("SESSION_TOKEN=" + token, flush=True)
    uvicorn.run(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off")


if __name__ == "__main__":
    main()
