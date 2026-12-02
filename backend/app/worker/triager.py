"""CTO triage run for one blocked task (autonomy 2b)."""

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import control, triage
from app.core.events import commit
from app.core.providers.base import Outcome, Provider
from app.db.enums import ProjectStatus, RunKind, TaskStatus
from app.db.models import Project, Task
from app.worker import cto_job

log = logging.getLogger("worker.triage")


async def execute(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    task_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    async with sm() as session:
        task = await session.scalar(
            select(Task).where(Task.id == task_id).with_for_update(skip_locked=True)
        )
        if (
            task is None
            or TaskStatus(task.status) != TaskStatus.BLOCKED
            or not task.needs_triage
            or task.triage_count > 0
        ):
            return
        project = await session.get(Project, task.project_id)
        if (
            project is None
            or project.deleted_at is not None
            or project.status != ProjectStatus.ACTIVE
        ):
            return
        cto = await cto_job.cto_agent(session)
        if cto is None:
            task.needs_triage = False  # no CTO: it stays blocked for me
            await commit(session)
            return
        job = await cto_job.start(
            session,
            cto=cto,
            kind=RunKind.TRIAGE,
            project_id=project.id,
            task_id=task.id,
            system_prompt=triage.TRIAGE_SYSTEM,
            prompt=await triage.build_prompt(session, task),
            schema=triage.TRIAGE_SCHEMA,
            reason="CTO triage of a blocked task",
            message=f"CTO is triaging blocked task #{task.id} '{task.title}' ({cto.default_model})",
            event="task.triage_started",
        )
        await commit(session)

    result = await cto_job.call(sm, provider, job, active_run_ids)

    async with sm() as session:
        task = await session.get(Task, task_id, with_for_update=True)
        project = await session.get(Project, task.project_id) if task else None
        run, pause = await cto_job.settle(session, job.run_id, result)
        still_blocked = task is not None and TaskStatus(task.status) == TaskStatus.BLOCKED
        if task is None or project is None or not still_blocked:
            await commit(session)  # I changed the task meanwhile: nothing to apply
            return
        decided = result.outcome == Outcome.SUCCEEDED and (result.result or {}).get("decision")
        if decided:
            await triage.apply_decision(session, task, project, result.result or {}, run_id=run.id)
        elif pause is None:  # usage limits just wait: the task keeps `needs_triage`
            await triage.failed(
                session, task, result.error or "no decision returned", run_id=run.id
            )
        if pause is not None:
            await control.auto_pause(session, pause[0], until=pause[1])
        await commit(session)
