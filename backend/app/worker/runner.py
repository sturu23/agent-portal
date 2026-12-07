"""Developer runs: claim → provider run → finalize (spec 5), plus shared run helpers.

Success → commit to the task branch → `checks` (app.worker.pipeline takes it from there:
checks → review → my approval → merge). No changes at all → `done` directly.
"""

import asyncio
import contextlib
import logging
import os
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.core import (
    activity,
    approvals,
    autopilot,
    checks,
    control,
    dev_tools,
    envs,
    git_ops,
    memory,
    quick,
    repo_map,
    router,
    usage,
    wiki,
)
from app.core import tasks as task_core
from app.core.context import NO_COMMANDS_NOTE, build_task_prompt
from app.core.events import commit, emit, publish_live
from app.core.providers.base import MISSING_CAUSES, Outcome, Provider, RunRequest, RunResult, Step
from app.core.settings_store import effective_budgets, get_setting
from app.db.enums import (
    ApprovalKind,
    ProjectStatus,
    ProviderKind,
    Risk,
    RunKind,
    RunStatus,
    StepType,
    TaskStatus,
)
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
    project_slug: str = ""
    project_config: dict[str, Any] = field(default_factory=dict)


def _fmt_tokens(n: int) -> str:
    return f"{n / 1000:.1f}k" if n >= 1000 else str(n)


async def _route(session: AsyncSession, task: Task, agent: Agent) -> router.Choice:
    cfg = await get_setting(session, "router")
    if await autopilot.enabled(session):  # no Opus approval: drop to Sonnet instead
        cfg = {**cfg, "opus_over_budget_action": "sonnet"}
    return router.choose(
        override=task.model_override,
        complexity=task.complexity,
        risk=task.risk,
        fail_counts=task.fail_count_by_model or {},
        agent_default=agent.default_model,
        allowed=list(agent.allowed_models),
        cfg=cfg,
        opus_used=await usage.tokens_used_today(session, model=router.OPUS),
        opus_budget=(await effective_budgets(session))["daily_opus_token_budget"],
        opus_approved=await approvals.has_approved(session, ApprovalKind.OPUS, task.id),
    )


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

    pipe = await get_setting(session, "pipeline")
    max_runs = int(pipe.get("max_runs_per_task") or 3)
    if task.dev_runs >= max_runs:
        reason = f"{task.dev_runs} developer runs used (max {max_runs} per task)"
        task_core.block_for_triage(session, task, actor="system", reason=reason)
        await commit(session)
        return None

    tokens_left = None
    budget = usage.task_budget(task, pipe)
    if budget is not None:
        spent = await usage.task_tokens_spent(session, task.id)
        if spent >= budget:
            reason = usage.budget_reason(spent, budget)
            task_core.block_for_triage(session, task, actor="system", reason=reason)
            await commit(session)
            return None
        tokens_left = budget - spent

    choice = await _route(session, task, agent)
    if (
        task.quick
        and not task.model_override
        and quick.MODEL in (agent.allowed_models or [quick.MODEL])
    ):
        choice = router.Choice(quick.MODEL, "quick mode")
    if choice.blocked:
        task_core.block_for_triage(session, task, actor="system", reason=choice.blocked)
        await commit(session)
        return None
    if choice.gate == "opus" and await autopilot.enabled(session):
        # Autopilot never asks: Sonnet isn't allowed for this agent, so Opus runs anyway.
        choice = router.Choice(choice.model, f"{choice.reason}; autopilot: runs anyway")
    if choice.gate == "opus":
        await approvals.request(
            session,
            ApprovalKind.OPUS,
            project_id=project.id,
            task_id=task.id,
            message=f"Task #{task.id} '{task.title}' needs Opus; today's Opus budget is used up",
        )
        task_core.change_status(
            session, task, S.BLOCKED, actor="system", reason="waiting for Opus approval"
        )
        await commit(session)
        return None
    model, model_reason = choice.model, choice.reason

    task.estimated_tokens = router.estimate_tokens(
        task.complexity, await usage.recent_run_tokens(session, task.complexity)
    )
    threshold = await approvals.cost_threshold(session, project)
    if (
        threshold
        and task.estimated_tokens > threshold
        and not await approvals.has_approved(session, ApprovalKind.COST, task.id)
    ):
        await approvals.request(
            session,
            ApprovalKind.COST,
            project_id=project.id,
            task_id=task.id,
            message=f"Task #{task.id} '{task.title}' is estimated at "
            f"{_fmt_tokens(task.estimated_tokens)} tokens (threshold {_fmt_tokens(threshold)})",
            payload={"estimated_tokens": task.estimated_tokens, "threshold": threshold},
        )
        task_core.change_status(
            session, task, S.BLOCKED, actor="system", reason="waiting for cost approval"
        )
        await commit(session)
        return None

    settings = get_settings()
    try:
        wt = await git_ops.ensure_worktree(
            project.repo_path,
            settings.worktree_root_path(),
            project.slug,
            task.id,
            slugify(task.title),
            project.default_branch,
            branch=task.branch,
        )
    except git_ops.RepoError as e:
        task_core.change_status(session, task, S.BLOCKED, actor="system", reason=str(e))
        await commit(session)
        return None

    dt = dev_tools.for_agent(
        agent.key, list(agent.allowed_tools), await get_setting(session, "dev_commands")
    )
    repo = await repo_map.build(wt.path, project.description)
    learned = await memory.prompt_block(session, task, agent.key)
    prompt, sizes = build_task_prompt(task, project, wt.branch, dt.commands, repo, learned)
    if task.quick:
        prompt += quick.PROMPT_NOTE
    mode = (await get_setting(session, "provider")).get("system_prompt_mode", "replace")
    account = await usage.claude_account(session)

    task_core.change_status(session, task, S.IN_PROGRESS, actor=agent.key)
    task.dev_runs += 1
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
            tools=dt.tools,
            max_turns=agent.max_turns,
            max_tool_calls=agent.max_tool_calls,
            timeout_s=agent.timeout_s,
            max_output_tokens=agent.max_output_tokens,
            max_budget_usd=budget_left,
            system_prompt_mode=mode,
            allowed_tools=dt.allowed,
            disallowed_tools=dt.disallowed,
            max_tokens=tokens_left,
        ),
        project_slug=project.slug,
        project_config=dict(project.config or {}),
    )


async def execute(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    task_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    await classify_if_needed(sm, provider, task_id)
    async with sm() as session:
        c = await claim(session, task_id)
    if c is None:
        return
    active = active_run_ids if active_run_ids is not None else set()
    active.add(c.run_id)
    try:
        await prepare_commands(sm, c)
        await _run_and_finalize(sm, provider, c)
    finally:
        active.discard(c.run_id)


async def prepare_commands(sm: async_sessionmaker[AsyncSession], c: Claim) -> None:
    """Give the agent's shell the project env (venv + tools first on PATH).

    Runs outside the row lock (installs can take minutes; the run is in `active_run_ids`,
    so lease recovery skips it). If the env can't be prepared, the run goes on without
    shell commands; the checks stage then reports the environment error to me.
    """
    req = c.request
    if dev_tools.BASH not in req.tools or req.allowed_tools is None:
        return
    if dev_tools.BASH in req.allowed_tools:
        return  # unrestricted Bash chosen by the user: nothing to set up
    try:
        _, tools = checks.plan(c.worktree.path, c.project_config)
        env = await envs.prepare(
            get_settings().env_root_path(), c.project_slug, c.worktree.path, tools
        )
        bin_dir = dev_tools.install_wrapper(get_settings().env_root_path() / "_portal_bin")
        path = env.vars.get("PATH") or os.environ.get("PATH", "")
        req.env = {
            **req.env,
            **env.vars,
            "PATH": str(bin_dir) + os.pathsep + path,
            # portal-test installs changed dependencies into this env before the tests
            "PORTAL_ENV_ROOT": str(get_settings().env_root_path()),
            "PORTAL_PROJECT": c.project_slug,
            "PORTAL_ENV_TOOLS": ",".join(sorted(tools)),
        }
        return
    except (envs.EnvError, OSError) as e:
        error = str(e)
    dt = dev_tools.without_commands(
        dev_tools.DevTools(req.tools, req.allowed_tools, req.disallowed_tools)
    )
    req.tools, req.allowed_tools = dt.tools, dt.allowed
    req.prompt += NO_COMMANDS_NOTE
    async with sm() as session:
        emit(
            session,
            "env.error",
            actor="system",
            project_id=c.project_id,
            task_id=c.task_id,
            run_id=c.run_id,
            message=f"No shell commands for this run (environment error): {error[:300]}",
            data={"error": error},
        )
        await commit(session)


async def classify_if_needed(
    sm: async_sessionmaker[AsyncSession], provider: Provider, task_id: int
) -> None:
    """Tasks created outside planning get complexity + risk from one short Haiku call.

    Best effort: if it fails, the router falls back to the agent's default model.
    """
    async with sm() as session:
        task = await session.get(Task, task_id)
        if (
            task is None
            or S(task.status) != S.READY
            or task.model_override
            or (task.complexity is not None and task.risk is not None)
        ):
            return
        router_cfg = await get_setting(session, "router")
        model = router_cfg.get("helper_model") or router.HAIKU
        helper_tokens = int(router_cfg.get("helper_max_output_tokens") or 2000)
        account = await usage.claude_account(session)
        now = datetime.now(UTC)
        run = Run(
            task_id=task.id,
            project_id=task.project_id,
            kind=RunKind.HELPER,
            provider="claude_code",
            account_id=account.id if account else None,
            model=model,
            model_reason="helper: classify task",
            status=RunStatus.RUNNING,
            started_at=now,
            lease_until=now + timedelta(seconds=LEASE_S),
        )
        session.add(run)
        await session.flush()
        run_id, prompt = run.id, router.classify_prompt(task.title, task.description)
        await session.commit()

    req = RunRequest(
        model=model,
        system_prompt=router.CLASSIFY_SYSTEM,
        prompt=prompt,
        cwd=get_settings().worktree_root_path(),
        tools=[],
        max_turns=2,
        max_tool_calls=0,
        timeout_s=120,
        max_output_tokens=helper_tokens,
        result_schema=router.CLASSIFY_SCHEMA,
    )
    result = await _run_quiet(provider, req)

    async with sm() as session:
        run = await session.get(Run, run_id)
        task = await session.get(Task, task_id, with_for_update=True)
        assert run is not None and task is not None
        record_usage(run, result)
        r = result.result or {}
        ok = result.outcome == Outcome.SUCCEEDED and r.get("complexity") in range(1, 6)
        run.status = RunStatus.SUCCEEDED if ok else RunStatus.FAILED
        run.result, run.error = result.result, None if ok else (result.error or "no score")
        if ok and task.complexity is None:
            task.complexity = int(r["complexity"])
            task.risk = Risk(r.get("risk") or "medium")
            task.complexity_reason = str(r.get("reason") or "")[:500]
        emit(
            session,
            "task.classified" if ok else "task.classify_failed",
            actor="system",
            project_id=task.project_id,
            task_id=task.id,
            run_id=run.id,
            message=(
                f"Task #{task.id} scored complexity {task.complexity}, {task.risk} risk"
                if ok
                else f"Task #{task.id} could not be scored ({run.error}); using agent default"
            ),
        )
        await commit(session)


async def _run_quiet(provider: Provider, req: RunRequest) -> RunResult:
    """A short helper run without trace steps or cancellation (seconds long)."""

    async def no_steps(step: Step) -> None:
        return None

    async def never() -> bool:
        return False

    try:
        await asyncio.to_thread(req.cwd.mkdir, parents=True, exist_ok=True)
        return await provider.run(req, no_steps, never)
    except Exception as e:  # noqa: BLE001 — best effort
        return RunResult(outcome=Outcome.PROVIDER_ERROR, error=f"provider crashed: {e}")


def record_usage(run: Run, result: RunResult) -> None:
    u = result.usage
    run.input_tokens, run.output_tokens = u.input, u.output
    run.cache_read_tokens, run.cache_write_tokens = u.cache_read, u.cache_write
    run.cost_usd, run.cost_is_equivalent = result.cost_usd, result.cost_is_equivalent
    if not result.cost_is_equivalent:  # real API cost: the run went through the API fallback
        run.provider = ProviderKind.API
    run.num_turns, run.tool_calls = result.num_turns, result.tool_calls
    run.duration_ms, run.session_id = result.duration_ms, result.session_id
    run.finished_at, run.lease_until = datetime.now(UTC), None


async def _run_and_finalize(
    sm: async_sessionmaker[AsyncSession], provider: Provider, c: Claim
) -> None:
    result = await run_agent(sm, provider, c)
    async with sm() as session:
        await finalize(session, c, result)


async def record_step(
    sm: async_sessionmaker[AsyncSession], run_id: int, seq: int, step: Step
) -> None:
    """Store a trace step, keep the run's live token count, push it to the live feed."""
    async with sm() as s:
        s.add(
            RunStep(
                run_id=run_id,
                seq=seq,
                type=step.type,
                tool_name=step.tool_name,
                input_excerpt=step.input_excerpt,
                output_excerpt=step.output_excerpt,
            )
        )
        run = await s.get(Run, run_id)
        if run is not None and step.usage is not None:
            u = step.usage  # running totals; finalize overwrites them with the final numbers
            run.input_tokens, run.output_tokens = u.input, u.output
            run.cache_read_tokens, run.cache_write_tokens = u.cache_read, u.cache_write
        await s.commit()
        if run is not None:
            await publish_live(activity.step_payload(run, seq, step))


async def run_agent(
    sm: async_sessionmaker[AsyncSession], provider: Provider, c: Claim
) -> RunResult:
    """Run the provider for a claimed run: trace steps, cancel polling, lease heartbeat."""
    seq = 0
    step_lock = asyncio.Lock()

    async def on_step(step: Step) -> None:
        nonlocal seq
        async with step_lock:
            seq += 1
            await record_step(sm, c.run_id, seq, step)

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
    return result


async def finish_without_changes(session: AsyncSession, task: Task, actor: str) -> None:
    """Nothing to merge (e.g. research or an already-done change): done, branch removed."""
    project = await session.get(Project, task.project_id)
    task_core.change_status(session, task, S.DONE, actor=actor, reason="no code changes")
    if project is not None and task.worktree_path:
        await git_ops.remove_worktree(
            project.repo_path, Path(task.worktree_path), delete_branch=task.branch
        )
        task.worktree_path = None
    await session.flush()
    await task_core.promote_dependents(session, task.id)


async def _agent_failed(
    session: AsyncSession, task: Task, outcome: Outcome, actor: str, error: str | None
) -> None:
    """An agent problem (failed, timeout, out of rounds): never a reason for a bigger model.

    Only code-quality failures (checks, review: `pipeline.send_back`) escalate to Opus.
    Out of rounds or tool calls: the task is too big, CTO triage (split). Otherwise one
    more try on the same model; `max_runs_per_task` ends the retries. A manual model
    override is respected: no automatic retry, the task fails.
    """
    if task.model_override:
        task_core.change_status(session, task, S.FAILED, actor=actor, reason=error)
        return
    if outcome == Outcome.LIMIT:
        task_core.block_for_triage(
            session, task, actor="system", reason=f"ran out of room (split it?): {error}"
        )
        return
    task_core.change_status(session, task, S.READY, actor="system", reason=f"retry ({error})")


# Summaries that say the run lacked something a retry won't give it (web, a package).
CANNOT_RE = re.compile(
    r"\bno (?:internet|network|web) access\b"
    r"|\bwithout (?:internet|network|web) access\b"
    r"|\b(?:could ?n[o']t|cannot|can't|unable to) (?:reach|access|open|fetch|browse)"
    r" (?:the )?(?:internet|network|web)\b"
    r"|\bnot installed\b"
    r"|\b(?:not allowed|not permitted|unable|could ?n[o']t|cannot|can't|may not) to install\b"
    r"|\b(?:could ?n[o']t|cannot|can't|may not) install\b",
    re.I,
)


def reclassify(result: RunResult) -> tuple[Outcome, str | None]:
    """Outcomes no retry can change, called what they are (no retry, no model escalation):
    "nothing to fix" is a success; a run that failed after the CLI refused a tool or
    command (or that says so in `cause`), that ended "partial", or whose summary says it
    had no web access or could not install a package goes straight to CTO triage."""
    outcome, error = result.outcome, result.error
    res = result.result or {}
    cause = str(res.get("cause") or "")
    if outcome == Outcome.FAILED and cause == "nothing_to_fix":
        return Outcome.SUCCEEDED, None
    if cause == quick.TOO_BIG and outcome != Outcome.SUCCEEDED:
        summary = str(res.get("summary") or error or "")
        return Outcome.AGENT_BLOCKED, f"too big for one run (split it?): {summary}"
    failed = (Outcome.FAILED, Outcome.LIMIT, Outcome.AGENT_BLOCKED)
    if outcome in failed and (cause in MISSING_CAUSES or result.denials):
        what = "; ".join(result.denials[:3]) or cause.replace("_", " ")
        return Outcome.AGENT_BLOCKED, f"needs a tool or command it may not use ({what})" + (
            f": {error}" if error else ""
        )
    summary = str(res.get("summary") or "")
    if outcome == Outcome.FAILED and CANNOT_RE.search(f"{summary} {error or ''}"):
        return Outcome.AGENT_BLOCKED, f"lacks what a retry can't give it: {summary or error}"
    if outcome == Outcome.FAILED and res.get("status") == "partial":
        return Outcome.AGENT_BLOCKED, f"partial result: {summary or error}"
    return outcome, error


STOPPED = frozenset({Outcome.BUDGET, Outcome.LIMIT, Outcome.TIMEOUT})
LESSON_OUTCOMES = STOPPED | {Outcome.FAILED, Outcome.AGENT_BLOCKED}


async def resume_note(
    session: AsyncSession, run_id: int, error: str | None, files: list[str]
) -> str:
    """For the run after a stopped one: what is already done, so it doesn't start over."""
    last = await session.scalar(
        select(RunStep.output_excerpt)
        .where(RunStep.run_id == run_id, RunStep.type == StepType.TEXT)
        .order_by(RunStep.seq.desc())
        .limit(1)
    )
    names = ", ".join(files[:12]) or "none yet"
    return (
        f"Your previous run was stopped before it finished ({error or 'stopped'}). Its work is "
        f"committed on this branch (files changed vs main: {names}). Continue from there: "
        "check only what is left against the acceptance criteria, then finish. Do not re-read "
        "files you don't need or redo finished work."
        + (f"\nIts last note: {last[:400]}" if last else "")
    )


async def finalize(session: AsyncSession, c: Claim, result: RunResult) -> None:
    run = await session.get(Run, c.run_id, with_for_update=True)
    task = await session.get(Task, c.task_id, with_for_update=True)
    assert run is not None and task is not None
    now = datetime.now(UTC)
    cancel_then = await control.cancel_requested(c.run_id)
    await control.clear_cancel(c.run_id)
    # "Stop and retry with my note": whatever the run ended with, it goes back to the developer.
    retry_note = await control.pop_retry_note(c.run_id) if cancel_then == "retry_task" else None

    # Commit the agent's work to the task branch (success only) and record the diff.
    outcome, error = reclassify(result)
    if outcome == Outcome.SUCCEEDED:
        try:
            await git_ops.commit_all(c.worktree, f"task #{task.id}: {task.title} ({c.agent_key})")
            run.diff, run.files_changed = await git_ops.branch_diff(c.worktree)
        except git_ops.RepoError as e:
            outcome, error = Outcome.AGENT_BLOCKED, f"could not commit the agent's work: {e}"
    elif outcome in STOPPED or retry_note is not None:
        # Stopped mid-work (budget, rounds, time): keep the work on the branch and tell the
        # next run (or the triage split) where it stands, instead of starting blind.
        try:
            await git_ops.commit_all(
                c.worktree, f"task #{task.id}: work in progress (stopped: {outcome})"
            )
            run.diff, run.files_changed = await git_ops.branch_diff(c.worktree)
        except git_ops.RepoError as e:
            log.warning("task %s: could not keep stopped work: %s", task.id, e)
        task.feedback_kind = "stopped"
        task.feedback = await resume_note(session, c.run_id, error, run.files_changed)
    if not run.files_changed and result.result:
        run.files_changed = list(result.result.get("files_changed") or [])

    u = result.usage
    record_usage(run, result)
    run.result, run.error = result.result, error
    run.status = {
        Outcome.SUCCEEDED: RunStatus.SUCCEEDED,
        Outcome.TIMEOUT: RunStatus.TIMEOUT,
        Outcome.CANCELLED: RunStatus.CANCELLED,
    }.get(outcome, RunStatus.FAILED)

    # Subscription usage: remember it, pause before the limit is hit.
    pause: tuple[str, datetime] | None = None
    if result.rate_limit is not None:
        await usage.record_rate_limit(session, result.rate_limit, run)
        pause = usage.usage_pause(result.rate_limit, await get_setting(session, "usage_limits"))

    actor = c.agent_key
    stopped_for_note = (
        outcome in (Outcome.PROVIDER_ERROR, Outcome.USAGE_LIMITED, Outcome.CANCELLED)
        or retry_note is not None
    )
    if stopped_for_note:
        task.dev_runs = max(0, task.dev_runs - 1)  # not the agent's attempt: doesn't count
    if S(task.status) == S.IN_PROGRESS:
        if retry_note is not None:
            task.feedback = task_core.note_feedback(retry_note)
            task.feedback_kind = task_core.NOTE_KIND
            task.merge_approved_at = None
            task_core.change_status(
                session, task, S.READY, actor="user", reason="stopped: retry with my note"
            )
        elif quick.wants_goal(task, result.result):
            await quick.convert_to_goal(
                session, task, str((result.result or {}).get("summary") or "too big")
            )
        elif outcome == Outcome.SUCCEEDED:
            task.feedback, task.feedback_kind = None, None
            task.merge_approved_at = None  # new code needs a new approval
            if run.diff:
                task_core.change_status(session, task, S.CHECKS, actor=actor)
            else:
                await finish_without_changes(session, task, actor)
        elif outcome == Outcome.CANCELLED:
            target = S.CANCELLED if cancel_then == "cancel_task" else S.BLOCKED
            if target == S.CANCELLED:
                task.scheduled = False
            task_core.change_status(
                session, task, target, actor="user", reason="run cancelled by user"
            )
        elif outcome == Outcome.AGENT_BLOCKED:
            task_core.block_for_triage(session, task, actor=actor, reason=error or "agent blocked")
        elif outcome == Outcome.BUDGET:
            await session.flush()  # this run's tokens count
            spent = await usage.task_tokens_spent(session, task.id)
            budget = usage.task_budget(task, await get_setting(session, "pipeline")) or spent
            task_core.block_for_triage(
                session, task, actor="system", reason=usage.budget_reason(spent, budget)
            )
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
        else:  # FAILED, LIMIT, TIMEOUT: an agent problem
            await _agent_failed(session, task, outcome, actor, error)

    decisions = (result.result or {}).get("decisions") if outcome == Outcome.SUCCEEDED else None
    for d in (decisions or [])[:5]:
        if isinstance(d, dict) and str(d.get("decision") or "").strip():
            await wiki.add_decision(
                session,
                task.project_id,
                str(d["decision"]),
                str(d.get("reason") or ""),
                by=c.agent_key,
                task_id=task.id,
            )
    # The agent's own problems become lessons (not outages, limits or my cancel).
    if retry_note is None and outcome in LESSON_OUTCOMES and error:
        await memory.add_lesson(session, task, "run", error)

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
