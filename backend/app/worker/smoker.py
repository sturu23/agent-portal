"""Smoke check job (autonomy 3): plan `smoke` -> start the app in a throwaway checkout, probe it.

Runs no LLM. The checkout is the default branch (all of the goal's tasks are merged), removed
afterwards together with every process the apps started.
"""

import asyncio
import logging
import shutil

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.core import demos, envs, git_ops, goals, smoke
from app.core.events import commit, emit
from app.core.settings_store import get_setting
from app.db.enums import PlanStatus, ProjectStatus
from app.db.models import Plan, Project

log = logging.getLogger("worker.smoke")


async def check(
    repo: str,
    slug: str,
    branch: str,
    name: str,
    config: dict,
    cfg: dict,
    capture: smoke.Capture | None = None,
) -> smoke.SmokeReport:
    """Run the smoke check for one project. Never raises: problems become `skipped`.
    `name`: the checkout's folder name; `capture`: collect demo screenshots / examples."""
    settings = get_settings()
    try:
        path = await git_ops.detached_checkout(
            repo, settings.worktree_root_path(), slug, name, branch
        )
    except git_ops.RepoError as e:
        return smoke.SmokeReport(skipped=f"checkout failed: {e}")
    try:
        apps, tools = smoke.detect(path, config, int(cfg.get("max_probes") or 25))
        if not apps:
            return smoke.SmokeReport(skipped="no app detected (FastAPI, Next.js or Vite)")
        env = await envs.prepare(settings.env_root_path(), slug, path, tools)
        return await smoke.run(apps, env, cfg, capture)
    except envs.EnvError as e:
        return smoke.SmokeReport(skipped=f"environment error: {str(e)[:300]}")
    except OSError as e:
        return smoke.SmokeReport(skipped=f"could not run the smoke check: {e}")
    finally:
        await git_ops.remove_worktree(repo, path)


async def execute(sm: async_sessionmaker[AsyncSession], plan_id: int) -> None:
    async with sm() as session:
        plan = await session.scalar(
            select(Plan).where(Plan.id == plan_id).with_for_update(skip_locked=True)
        )
        if plan is None or plan.status != PlanStatus.SMOKE:
            return
        project = await session.get(Project, plan.project_id)
        if (
            project is None
            or project.deleted_at is not None
            or project.status != ProjectStatus.ACTIVE
        ):
            return
        repo, slug, branch = project.repo_path, project.slug, project.default_branch
        config, cfg = dict(project.config or {}), await get_setting(session, "smoke")
        capture = demos.capture_for(await demos.settings(session), demos.plan_capture_dir(plan_id))
        emit(
            session,
            "goal.smoke_started",
            actor="qa",
            project_id=project.id,
            message=f"QA is starting the app to smoke-check plan #{plan.id}",
            data={"plan_id": plan.id},
        )
        await commit(session)  # don't hold the row lock while the apps start

    try:
        if capture is not None:  # screenshots of an earlier round are replaced
            await asyncio.to_thread(shutil.rmtree, capture.dir, True)
        report = await check(repo, slug, branch, f"smoke-{plan_id}", config, cfg, capture)
    except Exception as e:  # noqa: BLE001 — a smoke bug must not strand the plan
        log.exception("smoke check of plan %s crashed", plan_id)
        report = smoke.SmokeReport(skipped=f"smoke check crashed: {e}")

    async with sm() as session:
        plan = await session.get(Plan, plan_id, with_for_update=True)
        project = await session.get(Project, plan.project_id) if plan else None
        if plan is None or project is None or plan.status != PlanStatus.SMOKE:
            return
        await goals.after_smoke(session, plan, project, report)
        await commit(session)
