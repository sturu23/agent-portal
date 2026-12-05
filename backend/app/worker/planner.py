"""One CTO planning run: queued plan -> read-only checkout -> plan JSON -> approval.

The CTO reads the repo in a throwaway detached checkout of the default branch (outside
any folder with a CLAUDE.md), with read-only tools. The checkout is removed afterwards.
"""

import asyncio
import contextlib
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.core import control, git_ops, planning, router, usage
from app.core.events import commit, emit
from app.core.providers.base import Outcome, Provider, RunRequest, RunResult, Step
from app.core.settings_store import effective_budgets, get_setting
from app.db.enums import PlanStatus, ProjectStatus, RunKind, RunStatus
from app.db.models import Agent, Plan, Project, Run, Task
from app.worker.runner import HEARTBEAT_S, LEASE_S, record_step, record_usage

log = logging.getLogger("worker.planner")


async def _model(session: AsyncSession, project_id: int, cto: Agent) -> tuple[str, str]:
    """Opus for the first plan of a project (spec 4), within the Opus budget."""
    has_tasks = await session.scalar(select(Task.id).where(Task.project_id == project_id).limit(1))
    if has_tasks is None and router.OPUS in cto.allowed_models:
        used = await usage.tokens_used_today(session, model=router.OPUS)
        if used < (await effective_budgets(session))["daily_opus_token_budget"]:
            return router.OPUS, "CTO planning of a new project"
        return cto.default_model, "new project, but the Opus daily budget is used up"
    return cto.default_model, "agent default"


async def claim(session: AsyncSession, plan_id: int) -> tuple[Run, RunRequest, str] | None:
    plan = await session.scalar(
        select(Plan).where(Plan.id == plan_id).with_for_update(skip_locked=True)
    )
    if plan is None or plan.status != PlanStatus.QUEUED:
        return None
    project = await session.get(Project, plan.project_id)
    cto = await session.scalar(select(Agent).where(Agent.key == "cto"))
    if project is None or project.deleted_at is not None or project.status != ProjectStatus.ACTIVE:
        return None
    if cto is None or not cto.enabled:
        plan.status, plan.error = PlanStatus.FAILED, "the CTO agent is disabled"
        await commit(session)
        return None

    try:
        path = await git_ops.detached_checkout(
            project.repo_path,
            get_settings().worktree_root_path(),
            project.slug,
            f"plan-{plan.id}",
            project.default_branch,
        )
    except git_ops.RepoError as e:
        plan.status, plan.error = PlanStatus.FAILED, str(e)
        await commit(session)
        return None

    previous = await session.get(Plan, plan.previous_id) if plan.previous_id else None
    prompt = planning.build_prompt(
        project=project,
        goal=plan.goal,
        agents=await planning.assignable_agents(session),
        tree=await asyncio.to_thread(planning.repo_tree, path),
        open_tasks=await planning.open_task_titles(session, project.id),
        previous=previous,
        feedback=plan.feedback,
    )
    model, reason = await _model(session, project.id, cto)
    account = await usage.claude_account(session)
    now = datetime.now(UTC)
    run = Run(
        project_id=project.id,
        agent_id=cto.id,
        kind=RunKind.PLAN,
        provider="claude_code",
        account_id=account.id if account else None,
        model=model,
        model_reason=reason,
        status=RunStatus.RUNNING,
        context_pack_sizes={"plan_prompt": (len(prompt) + 3) // 4},
        started_at=now,
        lease_until=now + timedelta(seconds=LEASE_S),
    )
    session.add(run)
    await session.flush()
    plan.status, plan.run_id = PlanStatus.PLANNING, run.id
    emit(
        session,
        "plan.started",
        actor="cto",
        project_id=project.id,
        run_id=run.id,
        message=f"CTO is planning '{plan.goal[:80]}' ({model})",
        data={"plan_id": plan.id},
    )
    await commit(session)
    mode = (await get_setting(session, "provider")).get("system_prompt_mode", "replace")
    req = RunRequest(
        model=model,
        system_prompt=cto.system_prompt,
        prompt=prompt,
        cwd=path,
        tools=list(cto.allowed_tools),
        max_turns=cto.max_turns,
        max_tool_calls=cto.max_tool_calls,
        timeout_s=cto.timeout_s,
        max_output_tokens=cto.max_output_tokens,
        result_schema=planning.PLAN_SCHEMA,
        system_prompt_mode=mode,
    )
    return run, req, project.repo_path


async def execute(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    plan_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    async with sm() as session:
        claimed = await claim(session, plan_id)
    if claimed is None:
        return
    run, req, repo = claimed
    run_id = run.id
    active = active_run_ids if active_run_ids is not None else set()
    active.add(run_id)
    seq = 0

    async def on_step(step: Step) -> None:
        nonlocal seq
        seq += 1
        await record_step(sm, run_id, seq, step)

    async def never() -> bool:
        return False

    async def heartbeat() -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            async with sm() as s:
                r = await s.get(Run, run_id)
                if r is not None:
                    r.lease_until = datetime.now(UTC) + timedelta(seconds=LEASE_S)
                    await s.commit()

    beat = asyncio.create_task(heartbeat())
    try:
        result = await provider.run(req, on_step, never)
    except Exception as e:  # noqa: BLE001
        log.exception("provider crashed on plan run %s", run_id)
        result = RunResult(outcome=Outcome.PROVIDER_ERROR, error=f"provider crashed: {e}")
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat
        active.discard(run_id)
        await git_ops.remove_worktree(repo, req.cwd)

    async with sm() as session:
        await finalize(session, plan_id, run_id, result)


async def finalize(session: AsyncSession, plan_id: int, run_id: int, result: RunResult) -> None:
    plan = await session.get(Plan, plan_id, with_for_update=True)
    run = await session.get(Run, run_id, with_for_update=True)
    assert plan is not None and run is not None
    project = await session.get(Project, plan.project_id)
    assert project is not None
    record_usage(run, result)
    run.result = result.result
    if result.rate_limit is not None:
        await usage.record_rate_limit(session, result.rate_limit, run)
        pause = usage.usage_pause(result.rate_limit, await get_setting(session, "usage_limits"))
        if pause is not None:
            await control.auto_pause(session, pause[0], until=pause[1])
    ok = result.outcome == Outcome.SUCCEEDED
    run.status = RunStatus.SUCCEEDED if ok else RunStatus.FAILED
    run.error = None if ok else result.error

    if ok:
        data = dict(result.result or {})
        dropped = planning.drop_check_only(data)
        if dropped:
            data["dropped"] = dropped
            emit(
                session,
                "plan.tasks_dropped",
                actor="system",
                project_id=project.id,
                run_id=run.id,
                message="Dropped tasks that only run tests, lint or the app: "
                + "; ".join(dropped)[:300],
                data={"plan_id": plan.id, "titles": dropped},
            )
        team = await planning.assignable_agents(session)
        web = planning.web_agent_keys(team)
        needs_web = planning.route_web_tasks(data, web)
        if needs_web:
            data["needs_web"] = needs_web
            await planning.ask_for_web(session, needs_web, project_id=project.id, plan_id=plan.id)
        plan.plan = result.result = data
        problems = planning.validate(data, {a.key for a in team}, set(web))
        if problems:
            plan.status, plan.error = PlanStatus.FAILED, "invalid plan: " + "; ".join(problems)
        else:
            await planning.submit(session, plan, project)
    elif result.outcome == Outcome.AGENT_BLOCKED:
        plan.status, plan.error = PlanStatus.FAILED, f"CTO needs input: {result.error}"
    elif result.outcome == Outcome.USAGE_LIMITED:
        plan.status, plan.error = PlanStatus.QUEUED, None  # runs again after the reset
        until = (result.rate_limit and result.rate_limit.resets_at) or datetime.now(
            UTC
        ) + timedelta(hours=1)
        await control.auto_pause(session, "Claude usage limit reached", until=until)
    else:  # provider error, timeout, limit: "retry" in the UI queues it again
        plan.status, plan.error = PlanStatus.FAILED, result.error

    emit(
        session,
        "plan.finished",
        actor="cto",
        project_id=project.id,
        run_id=run.id,
        message=f"Plan #{plan.id}: {plan.status}" + (f" ({plan.error})" if plan.error else ""),
        data={"plan_id": plan.id, "status": plan.status, "tokens": result.usage.total},
    )
    await commit(session)
