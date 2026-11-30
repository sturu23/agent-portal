"""One run of one task: claim → provider run → finalize (spec 5, Phase 2 pipeline).

Phase 2 pipeline: developer run only. Success → commit to the task branch → task `done`
(branch kept for review; checks, review and merge arrive in Phase 3).
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.core import control, git_ops, usage
from app.core import tasks as task_core
from app.core.context import build_task_prompt
from app.core.events import commit, emit
from app.core.providers.base import Outcome, Provider, RunRequest, RunResult, Step
from app.core.settings_store import get_setting
from app.db.enums import ProjectStatus, RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Project, Run, RunStep, Task
from app.schemas.projects import slugify

log = logging.getLogger("worker.runner")

LEASE_S = 120
HEARTBEAT_S = 30
S = TaskStatus


@dataclass
class Claim:
    run_id: int
    task_id: int
    project_id: int
    agent_key: str
    agent_name: str
    worktree: git_ops.Worktree
    request: RunRequest


def _fmt_tokens(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


async def claim(session: AsyncSession, task_id: int) -> Claim | None:
    """Lock a ready task, check budgets, prepare the worktree and create the run."""
    task = await session.scalar(
        select(Task).where(Task.id == task_id).with_for_update(skip_locked=True)
    )
    now = datetime.now(UTC)
    if task is None or S(task.status) != S.READY or (task.retry_at and task.retry_at > now):
        return None
    project = await session.get(Project, task.project_id)
    if project is None or project.deleted_at is not None or project.status != ProjectStatus.ACTIVE:
        return None
    agent = await session.get(Agent, task.assigned_agent_id) if task.assigned_agent_id else None
    if agent is None or not agent.enabled:
        task_core.change_status(
            session, task, S.BLOCKED, actor="system", reason="assigned agent missing or disabled"
        )
        await commit(session)
        return None

    if project.daily_token_budget is not None:
        used = await usage.tokens_used_today(session, project.id)
        if used >= project.daily_token_budget:
            log.info("project %s daily token budget reached (%s)", project.id, used)
            return None

    budget_left = None
    if agent.max_cost_per_task_usd is not None:
        budget_left = agent.max_cost_per_task_usd - await usage.task_cost_spent(session, task.id)
        if budget_left <= 0:
            task_core.change_status(
                session,
                task,
                S.BLOCKED,
                actor="system",
                reason=f"cost budget per task reached (${agent.max_cost_per_task_usd})",
            )
            await commit(session)
            return None

    settings = get_settings()
    try:
        wt = await git_ops.ensure_worktree(
            project.repo_path,
            settings.resolve_path(settings.worktree_root),
            project.slug,
            task.id,
            slugify(task.title),
            project.default_branch,
        )
    except git_ops.RepoError as e:
        task_core.change_status(session, task, S.BLOCKED, actor="system", reason=str(e))
        await commit(session)
        return None

    prompt, sizes = build_task_prompt(task, project, wt.branch)
    model = task.model_override or agent.default_model
    model_reason = "manual override" if task.model_override else "agent default"
    mode = (await get_setting(session, "provider")).get("system_prompt_mode", "replace")
    account = await usage.claude_account(session)

    task_core.change_status(session, task, S.IN_PROGRESS, actor=agent.key)
    task.branch, task.worktree_path = wt.branch, str(wt.path)
    task.model_chosen, task.model_reason = model, model_reason
    run = Run(
        task_id=task.id,
        project_id=project.id,
        agent_id=agent.id,
        kind=RunKind.DEV,
        provider="claude_code",
        account_id=account.id if account else None,
        model=model,
        model_reason=model_reason,
        status=RunStatus.RUNNING,
        context_pack_sizes=sizes,
        started_at=now,
        lease_until=now + timedelta(seconds=LEASE_S),
    )
    session.add(run)
    await session.flush()
    emit(
        session,
        "run.started",
        actor=agent.key,
        project_id=project.id,
        task_id=task.id,
        run_id=run.id,
        message=f"{agent.name} started task #{task.id} '{task.title}' ({model})",
        data={"model": model, "branch": wt.branch, "context_tokens": sum(sizes.values())},
    )
    await commit(session)
    return Claim(
        run_id=run.id,
        task_id=task.id,
        project_id=project.id,
        agent_key=agent.key,
        agent_name=agent.name,
        worktree=wt,
        request=RunRequest(
            model=model,
            system_prompt=agent.system_prompt,
            prompt=prompt,
            cwd=wt.path,
            tools=list(agent.allowed_tools),
            max_turns=agent.max_turns,
            max_tool_calls=agent.max_tool_calls,
            timeout_s=agent.timeout_s,
            max_output_tokens=agent.max_output_tokens,
            max_budget_usd=budget_left,
            system_prompt_mode=mode,
        ),
    )


async def execute(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    task_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    async with sm() as session:
        c = await claim(session, task_id)
    if c is None:
        return
    active = active_run_ids if active_run_ids is not None else set()
    active.add(c.run_id)
    try:
        await _run_and_finalize(sm, provider, c)
    finally:
        active.discard(c.run_id)


async def _run_and_finalize(
    sm: async_sessionmaker[AsyncSession], provider: Provider, c: Claim
) -> None:

    seq = 0
    step_lock = asyncio.Lock()

    async def on_step(step: Step) -> None:
        nonlocal seq
        async with step_lock, sm() as s:
            seq += 1
            s.add(
                RunStep(
                    run_id=c.run_id,
                    seq=seq,
                    type=step.type,
                    tool_name=step.tool_name,
                    input_excerpt=step.input_excerpt,
                    output_excerpt=step.output_excerpt,
                )
            )
            await s.commit()

    async def should_cancel() -> bool:
        return await control.cancel_requested(c.run_id) is not None

    async def heartbeat() -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            async with sm() as s:
                run = await s.get(Run, c.run_id)
                if run is not None:
                    run.lease_until = datetime.now(UTC) + timedelta(seconds=LEASE_S)
                    await s.commit()

    beat = asyncio.create_task(heartbeat())
    try:
        result = await provider.run(c.request, on_step, should_cancel)
    except Exception as e:  # noqa: BLE001 — a provider bug must not leave the task stuck
        log.exception("provider crashed on run %s", c.run_id)
        result = RunResult(outcome=Outcome.PROVIDER_ERROR, error=f"provider crashed: {e}")
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat

    async with sm() as session:
        await finalize(session, c, result)


async def finalize(session: AsyncSession, c: Claim, result: RunResult) -> None:
    run = await session.get(Run, c.run_id, with_for_update=True)
    task = await session.get(Task, c.task_id, with_for_update=True)
    assert run is not None and task is not None
    now = datetime.now(UTC)
    cancel_then = await control.cancel_requested(c.run_id)
    await control.clear_cancel(c.run_id)

    # Commit the agent's work to the task branch (success only) and record the diff.
    outcome, error = result.outcome, result.error
    if outcome == Outcome.SUCCEEDED:
        try:
            await git_ops.commit_all(c.worktree, f"task #{task.id}: {task.title} ({c.agent_key})")
            run.diff, run.files_changed = await git_ops.branch_diff(c.worktree)
        except git_ops.RepoError as e:
            outcome, error = Outcome.AGENT_BLOCKED, f"could not commit the agent's work: {e}"
    if not run.files_changed and result.result:
        run.files_changed = list(result.result.get("files_changed") or [])

    u = result.usage
    run.input_tokens, run.output_tokens = u.input, u.output
    run.cache_read_tokens, run.cache_write_tokens = u.cache_read, u.cache_write
    run.cost_usd, run.cost_is_equivalent = result.cost_usd, result.cost_is_equivalent
    run.num_turns, run.tool_calls = result.num_turns, result.tool_calls
    run.duration_ms, run.session_id = result.duration_ms, result.session_id
    run.result, run.error = result.result, error
    run.finished_at, run.lease_until = now, None
    run.status = {
        Outcome.SUCCEEDED: RunStatus.SUCCEEDED,
        Outcome.TIMEOUT: RunStatus.TIMEOUT,
        Outcome.CANCELLED: RunStatus.CANCELLED,
    }.get(outcome, RunStatus.FAILED)

    # Subscription usage: remember it, pause before the limit is hit.
    pause: tuple[str, datetime] | None = None
    if result.rate_limit is not None:
        await usage.record_rate_limit(session, result.rate_limit)
        pause = usage.usage_pause(result.rate_limit, await get_setting(session, "usage_limits"))

    actor = c.agent_key
    if S(task.status) == S.IN_PROGRESS:
        if outcome == Outcome.SUCCEEDED:
            task_core.change_status(session, task, S.DONE, actor=actor)
            await session.flush()
            await task_core.promote_dependents(session, task.id)
        elif outcome == Outcome.CANCELLED:
            target = S.CANCELLED if cancel_then == "cancel_task" else S.BLOCKED
            if target == S.CANCELLED:
                task.scheduled = False
            task_core.change_status(
                session, task, target, actor="user", reason="run cancelled by user"
            )
        elif outcome == Outcome.AGENT_BLOCKED:
            task_core.change_status(session, task, S.BLOCKED, actor=actor, reason=error)
        elif outcome == Outcome.USAGE_LIMITED:
            task_core.change_status(
                session, task, S.READY, actor="system", reason="Claude usage limit reached"
            )
            until = (result.rate_limit and result.rate_limit.resets_at) or now + timedelta(hours=1)
            pause = ("Claude usage limit reached", until)
        elif outcome == Outcome.PROVIDER_ERROR:
            backoff = (await get_setting(session, "pipeline")).get("provider_retry_backoff_s") or []
            attempts = (await get_setting(session, "pipeline")).get("provider_retry_attempts", 3)
            if task.provider_retries < attempts:
                delay = backoff[min(task.provider_retries, len(backoff) - 1)] if backoff else 60
                task.provider_retries += 1
                task.retry_at = now + timedelta(seconds=delay)
                task_core.change_status(
                    session,
                    task,
                    S.READY,
                    actor="system",
                    reason=f"provider error, retry {task.provider_retries}/{attempts} in {delay}s",
                )
            else:
                task_core.change_status(
                    session,
                    task,
                    S.BLOCKED,
                    actor="system",
                    reason=f"provider failed {attempts + 1} times: {error}",
                )
        else:  # FAILED, LIMIT, TIMEOUT: an agent problem, not retried automatically
            task_core.change_status(session, task, S.FAILED, actor=actor, reason=error)

    emit(
        session,
        "run.finished",
        actor=actor,
        project_id=c.project_id,
        task_id=task.id,
        run_id=run.id,
        message=(
            f"{c.agent_name} finished task #{task.id} '{task.title}': {outcome}"
            f" · {_fmt_tokens(u.total)} tokens · ${result.cost_usd:.4f}"
            + (f" · {error}" if error and outcome != Outcome.SUCCEEDED else "")
        ),
        data={
            "outcome": outcome.value,
            "tokens": u.total,
            "cost_usd": str(result.cost_usd),
            "num_turns": result.num_turns,
            "tool_calls": result.tool_calls,
            "files_changed": run.files_changed,
        },
    )
    if pause is not None:
        await control.auto_pause(session, pause[0], until=pause[1])
    await commit(session)
