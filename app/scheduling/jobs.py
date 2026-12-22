"""Celery tasks that evaluate and fire scheduled tasks.

`run_due_scheduled_tasks` runs on a fixed one-minute Celery Beat entry
(`crontab()`, see `app.tasks.celery_app`) — cron expressions are
minute-grained anyway, so a fixed per-minute tick is simpler than a
configurable interval and needs no new setting. It only enqueues; it never
runs an action inline, for the same reason every other fan-out job in this
app doesn't — one very large group could otherwise make the tick itself run
long.

Same two-part shape as `app.tasks.jobs`: an `async def _...` doing the real
work, plus a one-line synchronous `@celery_app.task` wrapper around
`asyncio.run(...)`.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit import log_event
from app.db import session as db_session
from app.db.models.audit_log import AuditOutcome
from app.db.models.scheduled_task import ScheduledTask
from app.db.models.scheduled_task_run import ScheduledTaskRun, ScheduledTaskRunStatus
from app.scheduling.actions import get_action
from app.scheduling.builtin_actions import register_builtin_actions
from app.scheduling.cron import compute_next_run
from app.scheduling.targets import resolve_target
from app.tasks.celery_app import celery_app
from app.tasks.job_runs import tracked

# `actor` for every audit entry this module writes — there's no HTTP
# request (and so no IP) behind a schedule firing on its own; this label is
# what distinguishes "the scheduler did this" from a human's IP address in
# the audit log.
_SCHEDULER_ACTOR = "scheduler (automatic)"

logger = logging.getLogger(__name__)

# Registering here too (as well as in app.main) covers running just the
# worker/beat process without ever importing app.main.
register_builtin_actions()


async def _run_due_scheduled_tasks() -> None:
    """Every enabled task whose `next_run_at` has passed gets a
    `run_scheduled_task` task enqueued, and its `next_run_at` is advanced
    immediately (before the task actually runs) — so a slow-running action
    can't cause this same task to be re-enqueued on the next tick before it
    has even started."""
    now = datetime.now(UTC)

    async with db_session.AsyncSessionLocal() as session:
        result = await session.execute(
            select(ScheduledTask).where(
                ScheduledTask.is_enabled, ScheduledTask.next_run_at <= now
            )
        )
        due = list(result.scalars().all())
        if not due:
            return

        for task in due:
            run_scheduled_task.delay(str(task.id))
            try:
                task.next_run_at = compute_next_run(task.cron_expression, now)
            except ValueError:
                # Shouldn't happen — expressions are validated on save — but
                # don't let a bad stored expression wedge this task into
                # firing every minute forever if it ever does.
                logger.exception(
                    "Disabling scheduled task %s: invalid cron expression %r",
                    task.id,
                    task.cron_expression,
                )
                task.is_enabled = False

        await session.commit()


@celery_app.task(name="app.scheduling.jobs.run_due_scheduled_tasks")
def run_due_scheduled_tasks() -> None:
    asyncio.run(tracked("run-due-scheduled-tasks", _run_due_scheduled_tasks()))


async def _run_scheduled_task(task_id: str) -> dict[str, Any]:
    """Execute one scheduled task: resolve its current target (Fabrics and,
    for a site target, that one site) and hand it to its action's `run`
    function (see `app.scheduling.actions`). Records only a short summary —
    the underlying action's own jobs record what happened per target."""
    started_at = datetime.now(UTC)

    async with db_session.AsyncSessionLocal() as session:
        task = await session.get(ScheduledTask, uuid.UUID(task_id))
        if task is None:
            return {"ok": False, "error": "Scheduled task not found."}

        action = get_action(task.action)
        if action is None:
            finished_at = datetime.now(UTC)
            task.last_run_at = finished_at
            task.last_run_summary = f'Unknown action "{task.action}" — nothing was run.'
            session.add(
                ScheduledTaskRun(
                    scheduled_task_id=task.id,
                    action=task.action,
                    status=ScheduledTaskRunStatus.FAILED,
                    summary=task.last_run_summary,
                    attempted=0,
                    skipped=0,
                    started_at=started_at,
                    finished_at=finished_at,
                )
            )
            await session.commit()
            logger.warning("run_scheduled_task(%s): %s", task.id, task.last_run_summary)
            await log_event(
                session,
                actor=_SCHEDULER_ACTOR,
                action="scheduled_task.fired",
                summary=f'Scheduled task "{task.name}" fired: {task.last_run_summary}',
                outcome=AuditOutcome.FAILURE,
                target_type="scheduled_task",
                target_id=task.id,
                target_label=task.name,
            )
            return {"ok": False, "error": task.last_run_summary}

        try:
            target = await resolve_target(session, task)
            result = await action.run(session, target, task.action_params or {})
        except Exception as exc:  # noqa: BLE001 - recorded, so the failure is visible
            logger.exception("run_scheduled_task(%s) crashed", task_id)
            await session.rollback()
            return await _record_crash(session, uuid.UUID(task_id), started_at, exc)

        summary = f"Triggered for {result.attempted} target(s)."
        if result.skipped:
            summary = (
                f"Triggered for {result.attempted} target(s), {result.skipped} skipped."
            )
        finished_at = datetime.now(UTC)
        task.last_run_at = finished_at
        task.last_run_summary = summary
        session.add(
            ScheduledTaskRun(
                scheduled_task_id=task.id,
                action=task.action,
                status=ScheduledTaskRunStatus.SUCCEEDED,
                summary=summary,
                attempted=result.attempted,
                skipped=result.skipped,
                started_at=started_at,
                finished_at=finished_at,
            )
        )
        await session.commit()

        await log_event(
            session,
            actor=_SCHEDULER_ACTOR,
            action="scheduled_task.fired",
            summary=f'Scheduled task "{task.name}" fired ({task.action}): {summary}',
            target_type="scheduled_task",
            target_id=task.id,
            target_label=task.name,
            details={"attempted": result.attempted, "skipped": result.skipped},
        )

        return {"ok": True, "attempted": result.attempted, "skipped": result.skipped}


async def _record_crash(
    session: AsyncSession, task_id: uuid.UUID, started_at: datetime, exc: Exception
) -> dict[str, Any]:
    """An action that raised is a failed run in the schedule's history, not
    just a line in the worker's log."""
    summary = f"Failed: {type(exc).__name__}: {str(exc)[:200]}"
    task = await session.get(ScheduledTask, task_id, populate_existing=True)
    if task is None:
        return {"ok": False, "error": summary}
    finished_at = datetime.now(UTC)
    task.last_run_at = finished_at
    task.last_run_summary = summary
    session.add(
        ScheduledTaskRun(
            scheduled_task_id=task.id,
            action=task.action,
            status=ScheduledTaskRunStatus.FAILED,
            summary=summary,
            attempted=0,
            skipped=0,
            started_at=started_at,
            finished_at=finished_at,
        )
    )
    await session.commit()
    await log_event(
        session,
        actor=_SCHEDULER_ACTOR,
        action="scheduled_task.fired",
        summary=f'Scheduled task "{task.name}" fired ({task.action}): {summary}',
        outcome=AuditOutcome.FAILURE,
        target_type="scheduled_task",
        target_id=task.id,
        target_label=task.name,
    )
    return {"ok": False, "error": summary}


@celery_app.task(name="app.scheduling.jobs.run_scheduled_task")
def run_scheduled_task(task_id: str) -> dict[str, Any]:
    return asyncio.run(_run_scheduled_task(task_id))
