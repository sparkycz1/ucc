"""The post-login landing page: a read-only overview aggregated from the
areas the current user has permission to see. No `Permission` gate at the
router level (unlike every other page) — anyone with a valid session gets
*a* dashboard, just with fewer sections, mirroring how `base.html`'s nav
already hides links a role can't use.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from fastapi import APIRouter, Depends, Request, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import get_current_user
from app.db.models.audit_log import AuditLogEntry, AuditOutcome
from app.db.models.console import Console
from app.db.models.device import Device
from app.db.models.fabric import Fabric
from app.db.models.release import Release
from app.db.models.role import Permission
from app.db.models.scheduled_task import ScheduledTask
from app.db.models.user import User
from app.db.session import get_db
from app.releases.service import visible_verdicts
from app.releases.verdicts import TargetVerdict, Verdict, auto_update_applies
from app.scheduling.targets import tasks_within_scope
from app.services.access_scope import allowed_fabric_ids
from app.web.templating import templates

router = APIRouter()


async def _inventory_stats(db: AsyncSession, scope: set[uuid.UUID] | None) -> dict[str, int]:
    """Counts across every Fabric `scope` allows (`None` = all)."""

    count = func.count
    fabrics = select(count(), count().filter(Fabric.last_sync_error.is_not(None))).select_from(
        Fabric
    )
    consoles = select(count()).select_from(Console)
    devices = (
        select(count(), count().filter(Device.is_online.is_(False)))
        .select_from(Device)
        .join(Console, Device.console_id == Console.id)
    )
    if scope is not None:
        fabrics = fabrics.where(Fabric.id.in_(scope))
        consoles = consoles.where(Console.fabric_id.in_(scope))
        devices = devices.where(Console.fabric_id.in_(scope))
    fabric_total, failing = (await db.execute(fabrics)).one()
    device_total, offline = (await db.execute(devices)).one()
    return {
        "fabrics": fabric_total,
        "consoles": (await db.execute(consoles)).scalar_one(),
        "devices": device_total,
        "devices_offline": offline,
        "fabrics_failing": failing,
    }


@dataclass
class WaitingRelease:
    """One release and how many consoles and devices wait for it, as far as
    one verdict goes (the same release can be GO here and STOP there)."""

    release: Release
    level: int | None
    name: str
    count: int = 0


@dataclass
class UpdateOverview:
    """Everything that could be updated now, by verdict."""

    go: int = 0
    stop: int = 0
    pending: int = 0
    auto_update_risks: int = 0
    ready: list[WaitingRelease] = field(default_factory=list)
    held: list[WaitingRelease] = field(default_factory=list)

    @property
    def total(self) -> int:
        return self.go + self.stop + self.pending


def _overview(found: list[tuple[Fabric, TargetVerdict]]) -> UpdateOverview:
    out = UpdateOverview()
    lists = {Verdict.GO: out.ready, Verdict.STOP: out.held}
    rows: dict[tuple[Verdict, uuid.UUID], WaitingRelease] = {}
    for _fabric, item in found:
        if item.verdict == Verdict.GO:
            out.go += 1
        elif item.verdict == Verdict.STOP:
            out.stop += 1
            out.auto_update_risks += auto_update_applies(item.target)
        else:
            out.pending += 1
        if item.release is None or item.verdict not in lists:
            continue
        row = rows.get((item.verdict, item.release.id))
        if row is None:
            target = item.target
            # What people call it: "U7-Pro", "Network", "UniFi OS UCG-Ultra".
            if target.device is not None:
                name = target.device.model_name or target.product
            elif target.app_name is None:
                name = f"UniFi OS {target.console.model_name or target.product}"
            else:
                name = target.app_name.capitalize()
            row = WaitingRelease(item.release, item.risk.level, name)
            rows[(item.verdict, item.release.id)] = row
            lists[item.verdict].append(row)
        row.count += 1
    out.held.sort(key=lambda r: (-(r.level or 0), -r.count))
    out.ready.sort(key=lambda r: -r.count)
    return out


@router.get("/dashboard")
async def show_dashboard(
    request: Request, db: AsyncSession = Depends(get_db), user: User = Depends(get_current_user)
) -> Response:
    context: dict[str, object] = {}
    if user.has_permission(Permission.FABRIC_VIEW):
        context["inventory_stats"] = await _inventory_stats(db, await allowed_fabric_ids(db, user))
        context["updates"] = _overview(await visible_verdicts(db, user))

    if user.has_permission(Permission.SCHEDULING_VIEW):
        # Filtered the same way `/scheduling` filters its own list — a
        # restricted account is shown only the schedules it could open.
        # Fetched unlimited then sliced, since the scope filter runs in
        # Python (see `app/web/routes/scheduling.py` for why).
        result = await db.execute(
            select(ScheduledTask)
            .where(ScheduledTask.is_enabled.is_(True))
            .order_by(ScheduledTask.next_run_at.is_(None), ScheduledTask.next_run_at.asc())
        )
        enabled_tasks = await tasks_within_scope(db, user, result.scalars().all())
        context["upcoming_tasks"] = enabled_tasks[:5]
        context["enabled_task_count"] = len(enabled_tasks)

    # Deliberately never scoped: `audit.view` is a single global permission
    # over the whole deployment's audit trail — a per-Fabric audit view would
    # be a worse security control than none. See wiki/Architecture.md.
    if user.has_permission(Permission.AUDIT_VIEW):
        result = await db.execute(
            select(AuditLogEntry).order_by(AuditLogEntry.created_at.desc()).limit(8)
        )
        context["recent_audit_entries"] = list(result.scalars().all())
        context["recent_denied_count"] = (
            await db.execute(
                select(func.count())
                .select_from(AuditLogEntry)
                .where(AuditLogEntry.outcome.in_([AuditOutcome.DENIED, AuditOutcome.FAILURE]))
            )
        ).scalar_one()

    return templates.TemplateResponse(request, "dashboard/index.html", context)
