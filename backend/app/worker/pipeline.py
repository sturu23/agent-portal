"""Task pipeline after the developer run (spec 5):

    in_progress ─► checks ─► review (reviewer, then security if `sensitive`) ─►
    awaiting_approval ─► (my approval) ─► merge ─► done

- checks: shell commands, no LLM. Dependencies are installed into the project's env first
  (only when manifests changed); install failures block the task as environment errors.
  Check failures send only the trimmed output back to the developer.
- review: the reviewer gets only the diff + acceptance criteria. Rejections go back to the
  developer; after `max_review_rounds` the task is blocked for me.
- The worker picks a task up again for each stage (Postgres is the source of truth), so a
  restart resumes at the current stage.
"""

import logging
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.core import approvals, checks, control, envs, git_ops, memory, router, usage
from app.core import tasks as task_core
from app.core.events import commit, emit
from app.core.providers.base import Outcome, Provider, RunRequest, RunResult
from app.core.settings_store import get_setting
from app.db.enums import ApprovalKind, ProjectStatus, RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Project, Run, Task
from app.schemas.projects import slugify
from app.worker import runner

log = logging.getLogger("worker.pipeline")
S = TaskStatus
REVIEW_DIFF_MAX_CHARS = 60_000

REVIEW_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["approved", "rejected"]},
        "summary": {"type": "string"},
        "notes": {"type": "array", "items": {"type": "string"}},
        "missing_tests": {"type": "boolean"},
    },
    "required": ["status", "summary", "notes", "missing_tests"],
}
# (agent key, run kind, extra instruction)
REVIEWERS = (
    ("reviewer", RunKind.REVIEW, ""),
    ("security", RunKind.SECURITY, "Focus only on auth, secrets, injection and unsafe input."),
)


async def execute(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    task_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    """Run the task's next stage, chosen by its status."""
    async with sm() as session:
        task = await session.get(Task, task_id)
        status = S(task.status) if task else None
        merge_ok = bool(task and task.merge_approved_at)
    if status == S.READY:
        await runner.execute(sm, provider, task_id, active_run_ids)
    elif status == S.CHECKS:
        await run_checks(sm, task_id)
    elif status == S.REVIEW:
        await run_review(sm, provider, task_id, active_run_ids)
    elif status == S.AWAITING_APPROVAL and merge_ok:
        from app.worker import merger  # merger imports this module

        await merger.merge(sm, task_id)


# --- shared --------------------------------------------------------------------------------


async def _lock(session: AsyncSession, task_id: int, status: S) -> tuple[Task, Project] | None:
    task = await session.scalar(
        select(Task).where(Task.id == task_id).with_for_update(skip_locked=True)
    )
    if task is None or S(task.status) != status:
        return None
    project = await session.get(Project, task.project_id)
    if project is None or project.deleted_at is not None or project.status != ProjectStatus.ACTIVE:
        return None
    return task, project


async def worktree(project: Project, task: Task) -> git_ops.Worktree:
    """The task's worktree (re-created from its branch if it was removed)."""
    return await git_ops.ensure_worktree(
        project.repo_path,
        get_settings().worktree_root_path(),
        project.slug,
        task.id,
        slugify(task.title),
        project.default_branch,
        branch=task.branch,
    )


CODE_QUALITY = frozenset({"checks", "review"})


async def send_back(
    session: AsyncSession, task: Task, feedback: str, *, kind: str, reason: str, actor: str
) -> None:
    task.feedback, task.feedback_kind = feedback, kind
    task.merge_approved_at = None
    if kind in CODE_QUALITY and task.model_chosen:
        # Failing checks / a rejected review count toward a bigger model (router); agent
        # problems (missing tools, packages, web, timeouts) never do.
        task.fail_count_by_model = router.after_failure(
            task.fail_count_by_model or {}, task.model_chosen
        )
    task_core.change_status(session, task, S.READY, actor=actor, reason=reason)


async def to_approval(session: AsyncSession, task: Task, project: Project, summary: str) -> None:
    """Checks and reviews passed: wait for my merge approval (or merge if the gate is off)."""
    task_core.change_status(session, task, S.AWAITING_APPROVAL, actor="system")
    if task.quick or not await approvals.gate_enabled(session, project, "approve_merge"):
        task.merge_approved_at = datetime.now(UTC)
        return
    last_dev = await session.scalar(
        select(Run)
        .where(Run.task_id == task.id, Run.kind == RunKind.DEV, Run.status == RunStatus.SUCCEEDED)
        .order_by(Run.id.desc())
        .limit(1)
    )
    await approvals.request(
        session,
        ApprovalKind.MERGE,
        project_id=project.id,
        task_id=task.id,
        run_id=last_dev.id if last_dev else None,
        message=f"Merge task #{task.id} '{task.title}' into {project.default_branch}",
        payload={
            "branch": task.branch,
            "files_changed": last_dev.files_changed if last_dev else [],
            "review": summary,
        },
    )


# --- checks --------------------------------------------------------------------------------


async def run_checks(sm: async_sessionmaker[AsyncSession], task_id: int) -> None:
    async with sm() as session:
        locked = await _lock(session, task_id, S.CHECKS)
        if locked is None:
            return
        task, project = locked
        try:
            wt = await worktree(project, task)
        except git_ops.RepoError as e:
            task_core.change_status(
                session, task, S.BLOCKED, actor="system", reason=str(e), stage="checks"
            )
            await commit(session)
            return
        config, slug = dict(project.config or {}), project.slug
        timeout = int((await get_setting(session, "pipeline")).get("check_timeout_s") or 900)
        await session.commit()  # don't hold the row lock while checks run

    planned, tools = checks.plan(wt.path, config)
    env_error: str | None = None
    installed: list[str] = []
    report = checks.Report([])
    if planned:
        try:
            env = await envs.prepare(get_settings().env_root_path(), slug, wt.path, tools)
            installed = env.installed
            report = await checks.run(planned, env, timeout_s=timeout)
        except envs.EnvError as e:
            env_error = str(e)
        except OSError as e:
            env_error = f"could not prepare the environment: {e}"
    base_sha = await git_ops.rev_parse(wt.path, wt.base_branch)

    async with sm() as session:
        locked = await _lock(session, task_id, S.CHECKS)
        if locked is None:
            return  # cancelled meanwhile
        task, project = locked
        if installed:
            emit(
                session,
                "env.installed",
                actor="system",
                project_id=project.id,
                task_id=task.id,
                message=f"Dependencies installed for {project.name}: {', '.join(installed)}",
            )
        if env_error is not None:
            emit(
                session,
                "env.error",
                actor="system",
                project_id=project.id,
                task_id=task.id,
                message=f"Environment error (not sent to the agent): {env_error[:300]}",
                data={"error": env_error},
            )
            task.checks_output = f"environment error:\n{env_error}"
            task_core.change_status(
                session,
                task,
                S.BLOCKED,
                actor="system",
                reason=f"environment error: {env_error[:500]}",
                stage="checks",
            )
            await commit(session)
            return
        await _checks_done(session, task, project, report, base_sha)
        await commit(session)


async def _checks_done(
    session: AsyncSession, task: Task, project: Project, report: checks.Report, base_sha: str | None
) -> None:
    summary = report.summary()
    emit(
        session,
        "checks.passed" if report.passed else "checks.failed",
        actor="system",
        project_id=project.id,
        task_id=task.id,
        message=f"Checks for task #{task.id}: {summary}",
        data={"results": [r.__dict__ for r in report.results]},
    )
    if report.passed:
        task.checks_output = summary
        task.checks_base_sha = base_sha
        task.last_error_hash = None
        if task.merge_approved_at is not None:  # re-check after a rebase: merge now
            task_core.change_status(session, task, S.AWAITING_APPROVAL, actor="system")
        elif await _next_reviewer(session, task) is not None:
            task_core.change_status(session, task, S.REVIEW, actor="system")
        else:
            await to_approval(session, task, project, "no reviewer enabled")
        return

    failure = report.failure_text()
    task.checks_output = failure
    first = " ".join(line.strip() for line in failure.splitlines()[:4])
    await memory.add_lesson(session, task, "checks", f"the checks failed: {first}")
    pipe = await get_setting(session, "pipeline")
    digest = checks.error_hash(failure)
    same = task.last_error_hash == digest
    task.last_error_hash = digest
    task.check_attempts += 1
    limit = int(pipe.get("max_check_attempts") or 3)
    if same or task.check_attempts >= limit:
        why = "same check error twice in a row" if same else f"checks failed {limit} times"
        task.feedback, task.feedback_kind = failure, "checks"
        task_core.block_for_triage(session, task, actor="system", reason=why)
        return
    await send_back(
        session,
        task,
        failure,
        kind="checks",
        reason=f"checks failed ({task.check_attempts}/{limit})",
        actor="system",
    )


# --- review --------------------------------------------------------------------------------


async def _next_reviewer(session: AsyncSession, task: Task) -> tuple[Agent, RunKind, str] | None:
    """The next review this round still needs: reviewer, then security for `sensitive`."""
    last_dev = await session.scalar(
        select(Run.id)
        .where(Run.task_id == task.id, Run.kind == RunKind.DEV, Run.status == RunStatus.SUCCEEDED)
        .order_by(Run.id.desc())
        .limit(1)
    )
    approved = {
        r.kind
        for r in (
            await session.scalars(
                select(Run).where(
                    Run.task_id == task.id,
                    Run.kind.in_([RunKind.REVIEW, RunKind.SECURITY]),
                    Run.status == RunStatus.SUCCEEDED,
                    Run.id > (last_dev or 0),
                )
            )
        ).all()
        if (r.result or {}).get("status") == "approved"
    }
    for key, kind, extra in REVIEWERS:
        if kind == RunKind.SECURITY and "sensitive" not in (task.labels or []):
            continue
        if kind in approved:
            continue
        agent = await session.scalar(select(Agent).where(Agent.key == key))
        if agent is not None and agent.enabled:
            return agent, kind, extra
    return None


REVIEW_RULES = (
    "Judge from the diff. Read only the changed files listed, and only where the diff is not "
    "enough. Reject only for bugs, unmet criteria, missing tests for new behavior or security "
    "problems; for minor issues (naming, small cleanups) approve and list them in notes. "
    "Notes: file:line + the fix."
)


def review_prompt(
    task: Task,
    diff: str,
    round_no: int,
    max_rounds: int,
    extra: str,
    files: list[str] | None = None,
) -> str:
    criteria = "\n".join(f"- {c}" for c in task.acceptance_criteria) or "- (none given)"
    if len(diff) > REVIEW_DIFF_MAX_CHARS:
        diff = diff[:REVIEW_DIFF_MAX_CHARS] + "\n… (diff truncated; Read the changed files)"
    changed = ", ".join((files or [])[:40]) or "(none)"
    return (
        f"Review task #{task.id}: {task.title}\n\n"
        f"Acceptance criteria:\n{criteria}\n\n"
        f"Review round {round_no} of {max_rounds}. Automated checks already passed."
        + (f" {extra}" if extra else "")
        + f"\n{REVIEW_RULES}\nChanged files: {changed}\n\n"
        f"Diff (task branch vs main):\n```diff\n{diff}\n```"
    )


def review_model(agent: Agent, task: Task, kind: RunKind, pipe: dict[str, Any]) -> tuple[str, str]:
    """Haiku reviews simple tasks (complexity ≤ `cheap_review_max_complexity`); security
    reviews and everything else use the reviewer's own model."""
    limit = pipe.get("cheap_review_max_complexity", 2)
    allowed = not agent.allowed_models or router.HAIKU in agent.allowed_models
    if kind == RunKind.REVIEW and task.quick and allowed:
        return router.HAIKU, "quick mode: Haiku reviewer"
    if (
        kind == RunKind.REVIEW
        and limit is not None
        and task.complexity is not None
        and task.complexity <= int(limit)
        and allowed
    ):
        return router.HAIKU, f"complexity {task.complexity} ≤ {limit}: Haiku reviewer"
    return agent.default_model, "reviewer default"


async def claim_review(session: AsyncSession, task_id: int) -> runner.Claim | None:
    locked = await _lock(session, task_id, S.REVIEW)
    if locked is None:
        return None
    task, project = locked
    if task.retry_at and task.retry_at > datetime.now(UTC):
        return None
    nxt = await _next_reviewer(session, task)
    if nxt is None:  # e.g. the reviewer was disabled meanwhile
        await to_approval(session, task, project, "no reviewer enabled")
        await commit(session)
        return None
    agent, kind, extra = nxt
    try:
        wt = await worktree(project, task)
        diff, files = await git_ops.branch_diff(wt)
    except git_ops.RepoError as e:
        task_core.change_status(
            session, task, S.BLOCKED, actor="system", reason=str(e), stage="review"
        )
        await commit(session)
        return None

    pipe = await get_setting(session, "pipeline")
    max_rounds = int(pipe.get("max_review_rounds") or 2)
    prompt = review_prompt(task, diff, task.review_round + 1, max_rounds, extra, files)
    model, model_reason = review_model(agent, task, kind, pipe)
    mode = (await get_setting(session, "provider")).get("system_prompt_mode", "replace")
    account = await usage.claude_account(session)
    now = datetime.now(UTC)
    run = Run(
        task_id=task.id,
        project_id=project.id,
        agent_id=agent.id,
        kind=kind,
        provider="claude_code",
        account_id=account.id if account else None,
        model=model,
        model_reason=model_reason,
        status=RunStatus.RUNNING,
        context_pack_sizes={"review_prompt": (len(prompt) + 3) // 4},
        files_changed=files,
        started_at=now,
        lease_until=now + timedelta(seconds=runner.LEASE_S),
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
        message=f"{agent.name} is reviewing task #{task.id} '{task.title}' "
        f"(round {task.review_round + 1})",
        data={"model": model, "kind": kind.value},
    )
    await commit(session)
    return runner.Claim(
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
            tools=[t for t in agent.allowed_tools if t == "Read"],  # the changed files only
            max_turns=agent.max_turns,
            max_tool_calls=agent.max_tool_calls,
            timeout_s=agent.timeout_s,
            max_output_tokens=agent.max_output_tokens,
            result_schema=REVIEW_SCHEMA,
            system_prompt_mode=mode,
        ),
    )


async def run_review(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    task_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    async with sm() as session:
        c = await claim_review(session, task_id)
    if c is None:
        return
    active = active_run_ids if active_run_ids is not None else set()
    active.add(c.run_id)
    try:
        result = await runner.run_agent(sm, provider, c)
    finally:
        active.discard(c.run_id)
    async with sm() as session:
        await finalize_review(session, c, result)


def format_review(agent_name: str, round_no: int, r: dict[str, Any]) -> str:
    lines = [f"{agent_name} (round {round_no}): {r.get('summary') or 'rejected'}"]
    lines += [f"- {n}" for n in r.get("notes") or []]
    if r.get("missing_tests"):
        lines.append("- Tests are missing for this change.")
    return "\n".join(lines)


async def finalize_review(session: AsyncSession, c: runner.Claim, result: RunResult) -> None:
    run = await session.get(Run, c.run_id, with_for_update=True)
    task = await session.get(Task, c.task_id, with_for_update=True)
    project = await session.get(Project, c.project_id)
    assert run is not None and task is not None and project is not None
    cancel_then = await control.cancel_requested(c.run_id)
    await control.clear_cancel(c.run_id)
    retry_note = await control.pop_retry_note(c.run_id) if cancel_then == "retry_task" else None
    runner.record_usage(run, result)
    run.result, run.error = result.result, result.error
    outcome = result.outcome
    run.status = {
        Outcome.SUCCEEDED: RunStatus.SUCCEEDED,
        Outcome.TIMEOUT: RunStatus.TIMEOUT,
        Outcome.CANCELLED: RunStatus.CANCELLED,
    }.get(outcome, RunStatus.FAILED)
    pause = None
    if result.rate_limit is not None:
        await usage.record_rate_limit(session, result.rate_limit, run)
        pause = usage.usage_pause(result.rate_limit, await get_setting(session, "usage_limits"))

    verdict = (result.result or {}).get("status") if outcome == Outcome.SUCCEEDED else None
    notes = [str(n) for n in (result.result or {}).get("notes") or []] if verdict else []
    approved_notes = f" ({len(notes)} notes)" if verdict == "approved" and notes else ""
    emit(
        session,
        "review.finished",
        actor=c.agent_key,
        project_id=project.id,
        task_id=task.id,
        run_id=run.id,
        message=f"{c.agent_name} on task #{task.id}: {verdict or outcome}{approved_notes}"
        + (f" — {(result.result or {}).get('summary', '')[:200]}" if verdict else ""),
        data={
            "verdict": verdict,
            "outcome": outcome.value,
            "tokens": result.usage.total,
            "notes": notes[:20],
        },
    )

    if S(task.status) == S.REVIEW:
        if retry_note is not None:  # "Stop and retry with my note" during the review
            await send_back(
                session,
                task,
                task_core.note_feedback(retry_note),
                kind=task_core.NOTE_KIND,
                reason="stopped: retry with my note",
                actor="user",
            )
        elif verdict == "approved":
            task.provider_retries = 0
            if await _next_reviewer(session, task) is None:
                await to_approval(session, task, project, (result.result or {}).get("summary", ""))
        elif verdict == "rejected":
            await _rejected(session, task, c, result.result or {})
        elif outcome == Outcome.USAGE_LIMITED:
            until = (result.rate_limit and result.rate_limit.resets_at) or datetime.now(
                UTC
            ) + timedelta(hours=1)
            pause = ("Claude usage limit reached", until)
        elif outcome == Outcome.PROVIDER_ERROR:
            await _review_retry(session, task, result.error)
        elif outcome == Outcome.CANCELLED and cancel_then == "cancel_task":
            task.scheduled = False
            task_core.change_status(session, task, S.CANCELLED, actor="user", reason="cancelled")
        else:
            task_core.change_status(
                session,
                task,
                S.BLOCKED,
                actor="system",
                reason=f"review run {outcome}: {result.error or ''}".strip(),
                stage="review",
            )
    if pause is not None:
        await control.auto_pause(session, pause[0], until=pause[1])
    await commit(session)


async def _rejected(session: AsyncSession, task: Task, c: runner.Claim, r: dict[str, Any]) -> None:
    task.review_round += 1
    notes = format_review(c.agent_name, task.review_round, r)
    why = "; ".join(str(n) for n in (r.get("notes") or [])[:2]) or str(r.get("summary") or "")
    await memory.add_lesson(session, task, "review", f"the reviewer rejected it: {why}")
    limit = int((await get_setting(session, "pipeline")).get("max_review_rounds") or 2)
    if task.review_round >= limit:
        task.feedback, task.feedback_kind = notes, "review"
        task_core.block_for_triage(
            session,
            task,
            actor=c.agent_key,
            reason=f"rejected in {task.review_round} review rounds",
        )
        return
    await send_back(
        session,
        task,
        notes,
        kind="review",
        reason=f"review round {task.review_round} rejected",
        actor=c.agent_key,
    )


async def _review_retry(session: AsyncSession, task: Task, error: str | None) -> None:
    pipe = await get_setting(session, "pipeline")
    attempts = int(pipe.get("provider_retry_attempts", 3))
    backoff = pipe.get("provider_retry_backoff_s") or [60]
    if task.provider_retries >= attempts:
        task_core.change_status(
            session,
            task,
            S.BLOCKED,
            actor="system",
            reason=f"review provider failed: {error}",
            stage="review",
        )
        return
    delay = backoff[min(task.provider_retries, len(backoff) - 1)]
    task.provider_retries += 1
    task.retry_at = datetime.now(UTC) + timedelta(seconds=delay)
