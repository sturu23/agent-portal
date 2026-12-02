"""CTO goal verification run (autonomy 2a): plan `verifying` -> complete | follow-ups | me."""

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import control, goals
from app.core.events import commit, emit
from app.core.providers.base import Outcome, Provider
from app.db.enums import PlanStatus, ProjectStatus, RunKind
from app.db.models import Plan, Project
from app.worker import cto_job

log = logging.getLogger("worker.verifier")


async def execute(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    plan_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    async with sm() as session:
        plan = await session.scalar(
            select(Plan).where(Plan.id == plan_id).with_for_update(skip_locked=True)
        )
        if plan is None or plan.status != PlanStatus.VERIFYING:
            return
        project = await session.get(Project, plan.project_id)
        if (
            project is None
            or project.deleted_at is not None
            or project.status != ProjectStatus.ACTIVE
        ):
            return
        cto = await cto_job.cto_agent(session)
        if cto is None:
            await goals._needs_input(
                session, plan, project, "the CTO agent is disabled", run_id=None
            )
            await commit(session)
            return
        job = await cto_job.start(
            session,
            cto=cto,
            kind=RunKind.VERIFY,
            project_id=project.id,
            task_id=None,
            system_prompt=goals.VERIFY_SYSTEM,
            prompt=await goals.build_prompt(session, plan),
            schema=goals.VERIFY_SCHEMA,
            reason="CTO goal verification",
            message=f"CTO is checking the goal of plan #{plan.id} ({cto.default_model})",
            event="goal.verify_started",
            data={"plan_id": plan.id},
        )
        await commit(session)

    result = await cto_job.call(sm, provider, job, active_run_ids)

    async with sm() as session:
        plan = await session.get(Plan, plan_id, with_for_update=True)
        project = await session.get(Project, plan.project_id) if plan else None
        run, pause = await cto_job.settle(session, job.run_id, result)
        if plan is None or project is None or plan.status != PlanStatus.VERIFYING:
            await commit(session)
            return
        ok = result.outcome == Outcome.SUCCEEDED and (result.result or {}).get("verdict")
        if ok:
            await goals.apply_verdict(session, plan, project, result.result or {}, run_id=run.id)
        elif pause is None:  # usage limits just wait: the plan stays `verifying`
            error = result.error or "no verdict returned"
            emit(
                session,
                "goal.verify_failed",
                actor="cto",
                project_id=project.id,
                run_id=run.id,
                message=f"Goal check of plan #{plan.id} failed: {error[:200]}",
                data={"plan_id": plan.id},
            )
            await goals.verification_failed(session, plan, project, error, run_id=run.id)
        if pause is not None:
            await control.auto_pause(session, pause[0], until=pause[1])
        await commit(session)
