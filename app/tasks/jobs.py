"""Background jobs processed by Celery (broker + result backend in Redis).

Every job in here follows the same two-part shape:

- `async def _do_the_thing(...)` — the real work. This app's logic is async
  all the way down (SQLAlchemy's async sessions, httpx), so that is where
  it lives.
- `@celery_app.task(name="...") def do_the_thing(...)` — a thin synchronous
  Celery task that does nothing but `asyncio.run(...)` the coroutine above.
  Celery tasks are synchronous; this is the seam between the two worlds, and
  it is deliberately kept to one line so there is never any logic that only
  exists on the sync side.

Task names are given explicitly and are a stable contract — see
`app.tasks.celery_app`'s module docstring.

DB sessions are always opened as `db_session.AsyncSessionLocal(...)` through
the module, never via a `from app.db.session import AsyncSessionLocal`
binding: each forked Celery worker child rebuilds that factory after the fork
(again, see `app.tasks.celery_app`), and a name captured at import time would
keep pointing at the parent's connection pool.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select

from app.audit import PURGE_ACTION, log_event, purge_before
from app.core.app_settings import get_or_create_app_settings
from app.core.security import DecryptionError
from app.db import session as db_session
from app.db.models.audit_log import AuditOutcome
from app.db.models.fabric import Fabric
from app.db.models.notification_log import NotificationLog
from app.db.models.notification_rule import NotificationEventType
from app.services import activity
from app.services.live_updates import KIND_INVENTORY, publish_fabric_event
from app.services.notifications import notify
from app.tasks.celery_app import celery_app
from app.tasks.job_runs import tracked
from app.unifi.client import SiteManagerError
from app.unifi.sync import sync_fabric as apply_fabric_sync

logger = logging.getLogger(__name__)

_SYNC_ACTOR = "inventory sync (automatic)"


async def _sync_fabric(fabric_id: str) -> dict[str, Any]:
    """Mirror one Fabric's consoles/apps/sites/devices from Site Manager.

    Not audit-logged on success — it is an unattended periodic sweep (see
    CLAUDE.md's audit-log rule). A *failure* is recorded on the Fabric
    itself (`last_sync_error`) and audit-logged only on the transition from
    healthy to failing, so a key that has been revoked doesn't write one
    audit entry per sweep forever."""
    async with db_session.AsyncSessionLocal() as session:
        fabric = await session.get(Fabric, uuid.UUID(fabric_id))
        if fabric is None:
            return {"ok": False, "error": "Fabric not found."}
        try:
            result = await apply_fabric_sync(session, fabric)
        except Exception as exc:  # noqa: BLE001 - any failure must show on the Fabric
            # Expected: Site Manager said no, or the stored key can't be
            # decrypted (`ENCRYPTION_KEY` changed). Anything else is a bug,
            # but the Fabric must not go on looking healthy because of it.
            if isinstance(exc, (SiteManagerError, DecryptionError)):
                error = str(exc)
            else:
                logger.exception("sync_fabric(%s) crashed", fabric_id)
                error = f"Unexpected error during the sync ({type(exc).__name__})."
            await session.rollback()
            fabric = await session.get(Fabric, uuid.UUID(fabric_id))
            if fabric is None:
                return {"ok": False, "error": "Fabric not found."}
            was_failing = fabric.last_sync_error is not None
            fabric.last_sync_error = error[:2000]
            await session.commit()
            if not was_failing:
                await notify(
                    session,
                    NotificationEventType.FABRIC_SYNC_FAILED,
                    fabric=fabric,
                    context={"details": error},
                )
                await log_event(
                    session,
                    actor=_SYNC_ACTOR,
                    action="fabric.sync",
                    summary=f'Inventory sync of Fabric "{fabric.name}" failed: {error}',
                    outcome=AuditOutcome.FAILURE,
                    target_type="fabric",
                    target_id=fabric.id,
                    target_label=fabric.name,
                )
            logger.warning("sync_fabric(%s) failed: %s", fabric_id, error)
            return {"ok": False, "error": error}
        await session.commit()
    await publish_fabric_event(fabric_id, KIND_INVENTORY)
    # Lazy: release_jobs imports this module's siblings, and is only needed
    # once a sync has succeeded.
    from app.tasks.release_jobs import discover_releases

    discover_releases.delay(fabric_id)
    return {
        "ok": True,
        "consoles": result.consoles,
        "sites": result.sites,
        "devices": result.devices,
    }


async def _sync_fabric_marked(fabric_id: str) -> dict[str, Any]:
    """`_sync_fabric`, shown as running in the activity indicator."""
    async with activity.running("sync", fabric_id, 300):
        return await _sync_fabric(fabric_id)


@celery_app.task(name="app.tasks.jobs.sync_fabric")
def sync_fabric(fabric_id: str) -> dict[str, Any]:
    return asyncio.run(_sync_fabric_marked(fabric_id))


# A Fabric is due a little early rather than a whole tick late.
_SYNC_SLACK = timedelta(seconds=30)


async def _sync_all_fabrics(now: datetime | None = None) -> int:
    """Beat's every-minute tick: enqueue one `sync_fabric` per enabled
    Fabric whose sync interval (its own, else the global one) has passed
    since it was last enqueued — never awaited inline, so one slow API key
    can't hold up the others. Returns how many were enqueued."""
    now = now or datetime.now(UTC)
    async with db_session.AsyncSessionLocal() as session:
        app_settings = await get_or_create_app_settings(session)
        fabrics = (
            await session.execute(select(Fabric).where(Fabric.is_enabled.is_(True)))
        ).scalars()
        due: list[str] = []
        for fabric in fabrics:
            interval = timedelta(
                seconds=fabric.inventory_sync_interval_seconds
                or app_settings.inventory_sync_interval_seconds
            )
            last = fabric.last_sync_attempt_at
            if last is not None and last.tzinfo is None:
                last = last.replace(tzinfo=UTC)
            if last is None or now - last >= interval - _SYNC_SLACK:
                fabric.last_sync_attempt_at = now
                due.append(str(fabric.id))
        await session.commit()
    for fabric_id in due:
        sync_fabric.delay(fabric_id)
    return len(due)


@celery_app.task(name="app.tasks.jobs.sync_all_fabrics")
def sync_all_fabrics() -> None:
    asyncio.run(tracked("sync-all-fabrics", _sync_all_fabrics()))


_AUDIT_PURGE_ACTOR = "retention policy (automatic)"


async def _purge_old_audit_log_entries() -> None:
    """Delete audit log entries older than `AppSettings.
    audit_log_retention_days` — a fixed daily sweep, same shape as
    the other Beat-driven sweeps, since "once a day" needs no configurable
    interval of its own (only *how many days to keep* is configurable, on the
    Settings page).

    Only ever deletes from the oldest end, never from the middle, and
    records where it stopped, so `app.audit.verify_chain` keeps passing for
    the entries that remain (see `app.audit.purge_before`). Skipped entirely
    when retention is unset (`None` = keep forever, the default).
    """
    async with db_session.AsyncSessionLocal() as session:
        app_settings = await get_or_create_app_settings(session)
        retention_days = app_settings.audit_log_retention_days
        if not retention_days:
            return

        deleted_count = await purge_before(
            session, datetime.now(UTC) - timedelta(days=retention_days)
        )
        if not deleted_count:
            return

        await log_event(
            session,
            actor=_AUDIT_PURGE_ACTOR,
            action=PURGE_ACTION,
            summary=(
                f"Purged {deleted_count} audit log entr"
                f"{'y' if deleted_count == 1 else 'ies'} older than "
                f"{retention_days} day(s)"
            ),
            details={"deleted_count": deleted_count, "retention_days": retention_days},
        )


@celery_app.task(name="app.tasks.jobs.purge_old_audit_log_entries")
def purge_old_audit_log_entries() -> None:
    asyncio.run(tracked("purge-old-audit-log-entries", _purge_old_audit_log_entries()))


_NOTIFICATION_LOG_PURGE_ACTOR = "retention policy (automatic)"


async def _purge_old_notification_logs() -> None:
    """Delete `NotificationLog` rows older than `AppSettings.
    notification_log_retention_days` — same shape as
    `_purge_old_audit_log_entries` above, including being skipped
    entirely when retention is unset (`None` = keep forever). This is
    delivery history only; the `notification_rule.*` audit trail for
    rule/template changes is a separate table with its own retention."""
    async with db_session.AsyncSessionLocal() as session:
        app_settings = await get_or_create_app_settings(session)
        retention_days = app_settings.notification_log_retention_days
        if not retention_days:
            return

        cutoff = datetime.now(UTC) - timedelta(days=retention_days)
        count_result = await session.execute(
            select(func.count())
            .select_from(NotificationLog)
            .where(NotificationLog.sent_at < cutoff)
        )
        deleted_count = count_result.scalar_one()
        if not deleted_count:
            return

        await session.execute(delete(NotificationLog).where(NotificationLog.sent_at < cutoff))
        await session.commit()

        await log_event(
            session,
            actor=_NOTIFICATION_LOG_PURGE_ACTOR,
            action="notification_logs.purge",
            summary=(
                f"Purged {deleted_count} notification log entr"
                f"{'ies' if deleted_count != 1 else 'y'} older than {retention_days} day(s)"
            ),
            details={"deleted_count": deleted_count, "retention_days": retention_days},
        )


@celery_app.task(name="app.tasks.jobs.purge_old_notification_logs")
def purge_old_notification_logs() -> None:
    asyncio.run(tracked("purge-old-notification-logs", _purge_old_notification_logs()))
