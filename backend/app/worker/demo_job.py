"""Demo jobs: prepare a demo (milestone smoke run + Haiku summary) and turn my feedback into
tasks (tool-less CTO run). Both are status-driven: `demos.status` / `demos.feedback_state`."""

import asyncio
import logging
import shutil
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import control, demos, smoke
from app.core.events import commit, emit
from app.core.providers.base import Outcome, Provider
from app.core.settings_store import get_setting
from app.db.enums import DemoStatus, ProjectStatus, RunKind
from app.db.models import Demo, Project
from app.worker import cto_job, smoker

log = logging.getLogger("worker.demo")


def _move_capture(src: Path, dst: Path) -> None:
    """The goal's smoke screenshots become the demo's own (a later round replaces them)."""
    if src.resolve() == dst.resolve() or not src.is_dir():
        return
    shutil.rmtree(dst, ignore_errors=True)
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(src), str(dst))


async def _smoke(sm: async_sessionmaker[AsyncSession], demo_id: int) -> bool:
    """Milestone demo: start the app from main for screenshots / examples. False = gone."""
    async with sm() as session:
        demo = await session.scalar(
            select(Demo).where(Demo.id == demo_id).with_for_update(skip_locked=True)
        )
        if demo is None or demo.status != DemoStatus.SMOKE:
            return demo is not None
        project = await session.get(Project, demo.project_id)
        if project is None or project.deleted_at is not None:
            return False
        repo, slug, branch = project.repo_path, project.slug, project.default_branch
        config, cfg = dict(project.config or {}), await get_setting(session, "smoke")
        capture = demos.capture_for(await demos.settings(session), demos.demo_dir(demo_id))
        if capture is not None:  # a retake replaces the old screenshots
            await asyncio.to_thread(shutil.rmtree, capture.dir, True)
        emit(
            session,
            "demo.smoke_started",
            actor="qa",
            project_id=project.id,
            message=f"QA is starting the app for the demo of '{demos.clip(demo.title, 80)}'",
            data={"demo_id": demo_id},
        )
        await commit(session)
    try:
        report = await smoker.check(repo, slug, branch, f"demo-{demo_id}", config, cfg, capture)
    except Exception as e:  # noqa: BLE001 — never strand the demo
        log.exception("demo smoke run %s crashed", demo_id)
        report = smoke.SmokeReport(skipped=f"smoke run crashed: {e}")
    async with sm() as session:
        demo = await session.get(Demo, demo_id, with_for_update=True)
        if demo is None or demo.status != DemoStatus.SMOKE:
            return demo is not None
        demo.capture = report.capture.to_json() if report.capture is not None else {}
        demo.results = {**(demo.results or {}), "smoke": report.text() or None}
        demo.status = DemoStatus.BUILDING
        await commit(session)
    return True


async def build(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    demo_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    if not await _smoke(sm, demo_id):
        return
    async with sm() as session:
        demo = await session.scalar(
            select(Demo).where(Demo.id == demo_id).with_for_update(skip_locked=True)
        )
        if demo is None or demo.status != DemoStatus.BUILDING:
            return
        cap = dict(demo.capture or {})
        if cap.get("dir"):
            target = demos.demo_dir(demo.id)
            await asyncio.to_thread(_move_capture, Path(cap["dir"]), target)
            demo.capture = {**cap, "dir": str(target)}
        cto = await cto_job.cto_agent(session)
        if cto is None:
            await demos.mark_ready(session, demo, summary=None, error="the CTO agent is disabled")
            await commit(session)
            return
        router_cfg = await get_setting(session, "router")
        helper = router_cfg.get("helper_model")
        helper_tokens = int(router_cfg.get("helper_max_output_tokens") or 2000)
        job = await cto_job.start(
            session,
            cto=cto,
            kind=RunKind.DEMO,
            project_id=demo.project_id,
            task_id=None,
            system_prompt=demos.SUMMARY_SYSTEM,
            prompt=await demos.summary_prompt(session, demo),
            schema=demos.SUMMARY_SCHEMA,
            reason="demo summary",
            message=f"Writing the demo summary of '{demos.clip(demo.title, 80)}'",
            event="demo.summary_started",
            data={"demo_id": demo.id},
            model=helper,
            max_output_tokens=max(helper_tokens, demos.SUMMARY_MAX_OUTPUT_TOKENS),
        )
        await commit(session)

    result = await cto_job.call(sm, provider, job, active_run_ids)

    async with sm() as session:
        demo = await session.get(Demo, demo_id, with_for_update=True)
        run, pause = await cto_job.settle(session, job.run_id, result)
        if demo is None or demo.status != DemoStatus.BUILDING:
            await commit(session)
            return
        text = str((result.result or {}).get("summary") or "").strip()
        if result.outcome == Outcome.SUCCEEDED and text:
            await demos.mark_ready(session, demo, summary=text, error=None)
        elif pause is None:  # a usage limit just waits; anything else: show it without
            error = result.error or "no summary returned"
            await demos.mark_ready(session, demo, summary=None, error=error)
        if pause is not None:
            await control.auto_pause(session, pause[0], until=pause[1])
        await commit(session)


async def feedback(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    demo_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    async with sm() as session:
        demo = await session.scalar(
            select(Demo).where(Demo.id == demo_id).with_for_update(skip_locked=True)
        )
        if demo is None or demo.feedback_state != "queued":
            return
        project = await session.get(Project, demo.project_id)
        if project is None or project.status != ProjectStatus.ACTIVE:
            return
        plan, left = await demos.rounds_left(session, demo)
        no_rounds = plan is not None and left <= 0
        cto = await cto_job.cto_agent(session)
        if no_rounds or cto is None:
            demo.feedback_state = "rejected"
            error = (
                demos.round_limit_message(plan.rounds)
                if no_rounds and plan is not None
                else "the CTO agent is disabled"
            )
            demo.feedback_result = {"error": error}
            emit(
                session,
                "demo.feedback_rejected",
                actor="system",
                project_id=demo.project_id,
                message=f"Demo feedback not processed: {error}",
                data={"demo_id": demo.id},
            )
            await commit(session)
            return
        demo.feedback_state = "processing"
        job = await cto_job.start(
            session,
            cto=cto,
            kind=RunKind.FEEDBACK,
            project_id=demo.project_id,
            task_id=None,
            system_prompt=demos.FEEDBACK_SYSTEM,
            prompt=await demos.feedback_prompt(session, demo),
            schema=demos.FEEDBACK_SCHEMA,
            reason="demo feedback",
            message=f"CTO turns your feedback on '{demos.clip(demo.title, 80)}' into tasks",
            event="demo.feedback_started",
            data={"demo_id": demo.id},
        )
        await commit(session)

    result = await cto_job.call(sm, provider, job, active_run_ids)

    async with sm() as session:
        demo = await session.get(Demo, demo_id, with_for_update=True)
        run, pause = await cto_job.settle(session, job.run_id, result)
        if demo is None or demo.feedback_state != "processing":
            await commit(session)
            return
        if result.outcome == Outcome.SUCCEEDED and result.result is not None:
            await demos.apply_feedback(session, demo, result.result, run_id=run.id)
        elif pause is not None:
            demo.feedback_state = "queued"  # try again after the usage window
        else:
            demo.feedback_state = "failed"
            demo.feedback_result = {"error": (result.error or "no answer")[:500]}
            emit(
                session,
                "demo.feedback_failed",
                actor="cto",
                project_id=demo.project_id,
                run_id=run.id,
                message=f"Could not process your demo feedback: {(result.error or '')[:200]}",
                data={"demo_id": demo.id},
            )
        if pause is not None:
            await control.auto_pause(session, pause[0], until=pause[1])
        await commit(session)
