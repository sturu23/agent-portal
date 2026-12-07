"""Activity overview: what each agent is doing and where every task is in the pipeline.

Built for the Activity page in one request; the page then stays current through the SSE
feed (events + ephemeral `step` frames published by the worker for every trace step).
"""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import PurePath
from typing import Any
from urllib.parse import urlparse

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Project, Run, RunStep, Task

S = TaskStatus
RECENT_WINDOW = timedelta(hours=24)
LIVE_STEPS = 3
RECENT_RUNS = 10
MAX_PIPELINE_TASKS = 100
_ARG = re.compile(
    r'"(file_path|notebook_path|path|pattern|command|query|url)":\s*"((?:[^"\\]|\\.)*)'
)


# --- Plain-words trace steps ---------------------------------------------------------------


def _args(excerpt: str | None) -> dict[str, str]:
    if not excerpt:
        return {}
    try:
        data = json.loads(excerpt)
        if isinstance(data, dict):
            return {k: str(v) for k, v in data.items()}
    except json.JSONDecodeError:
        pass  # excerpts are truncated: fall back to picking the known keys
    return {k: v.replace("\\\\", "\\").replace('\\"', '"') for k, v in _ARG.findall(excerpt)}


def _short(text: str, n: int = 60) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


def describe_step(
    type_: str, tool: str | None, input_excerpt: str | None, output_excerpt: str | None
) -> str | None:
    """One trace step in plain words ("Reading tts.py"). None = not worth showing."""
    if type_ == "system":
        return "Starting up"
    if type_ == "text":
        return _short(output_excerpt or "", 80) or None
    if type_ == "tool_result":
        if output_excerpt and output_excerpt.startswith("ERROR:"):
            return "Tool error: " + _short(output_excerpt[6:], 60)
        return None
    if type_ != "tool_use":
        return None
    a = _args(input_excerpt)
    path = a.get("file_path") or a.get("notebook_path") or a.get("path") or ""
    name = PurePath(path.replace("\\", "/")).name if path else "a file"
    match tool:
        case "Read":
            return f"Reading {name}"
        case "Edit" | "MultiEdit" | "NotebookEdit":
            return f"Editing {name}"
        case "Write":
            return f"Writing {name}"
        case "Grep":
            return f"Searching for “{_short(a.get('pattern', ''), 40)}”"
        case "Glob":
            return f"Looking for {_short(a.get('pattern', 'files'), 40)}"
        case "Bash":
            return f"Running {_short(a.get('command', 'a command'), 50)}"
        case "WebSearch":
            return f"Searching the web for “{_short(a.get('query', ''), 40)}”"
        case "WebFetch":
            return f"Reading {urlparse(a.get('url', '')).netloc or 'a web page'}"
        case "StructuredOutput":
            return "Writing up the result"
        case "TodoWrite":
            return "Updating its to-do list"
        case _:
            return f"Using {tool}"


def step_payload(run: Run, seq: int, step: Any) -> dict[str, Any]:
    """Ephemeral SSE `step` frame (not stored as an event)."""
    u = step.usage
    return {
        "live": "step",
        "run_id": run.id,
        "task_id": run.task_id,
        "agent_id": run.agent_id,
        "seq": seq,
        "type": str(step.type),
        "tool_name": step.tool_name,
        "text": describe_step(
            str(step.type), step.tool_name, step.input_excerpt, step.output_excerpt
        ),
        "tokens": u.total if u is not None else None,
        "ts": datetime.now(UTC).isoformat(),
    }


# --- Pipeline stages -------------------------------------------------------------------------

STAGES = ("developer", "checks", "review", "security", "approval", "merged")
LABELS = {
    "developer": "დეველოპერი",
    "checks": "ტესტები",
    "review": "შემოწმება",
    "security": "Security",
    "approval": "ჩემი დასტური",
    "merged": "შეერთდა",
}
# done ✓ · running ● · waiting ⏳ (queued / needs me) · failed ✗ · pending (not reached yet)
BLOCKED_AT = {"checks": "checks", "review": "review", "merge": "merged"}
FEEDBACK_AT = {"checks": "checks", "review": "review", "conflict": "merged"}


def stages(
    task: Task, *, dev_running: bool, security_running: bool, has_merge: bool
) -> list[dict[str, str]]:
    names = [s for s in STAGES if s != "security" or "sensitive" in (task.labels or [])]
    status = S(task.status)
    state: dict[str, str] = {}

    def upto(stage: str, current: str) -> None:
        for s in names:
            if s == stage:
                state[s] = current
                break
            state[s] = "done"

    if status in (S.BACKLOG, S.READY):
        upto("developer", "waiting")
    elif status == S.IN_PROGRESS:
        upto("developer", "running" if dev_running else "waiting")
    elif status == S.CHECKS:
        upto("checks", "running")
    elif status == S.REVIEW:
        upto("security" if security_running else "review", "running")
    elif status == S.AWAITING_APPROVAL:
        if task.merge_approved_at is not None:
            upto("merged", "running")
        else:
            upto("approval", "waiting")
    elif status == S.DONE:
        for s in names:
            state[s] = "done"
        if not has_merge:  # finished without changes: nothing was merged
            state["merged"] = "skipped"
    elif status in (S.BLOCKED, S.FAILED):
        at = BLOCKED_AT.get(task.blocked_stage or "") or FEEDBACK_AT.get(
            task.feedback_kind or "", "developer"
        )
        upto(at if at in names else "developer", "failed")
    elif status == S.CANCELLED:
        for s in names:
            state[s] = "cancelled"
    return [{"key": s, "label": LABELS[s], "state": state.get(s, "pending")} for s in names]


# --- Overview ---------------------------------------------------------------------------------


def _tokens(r: Run) -> int:
    return r.input_tokens + r.output_tokens + r.cache_read_tokens + r.cache_write_tokens


WAITING_FOR = {
    S.CHECKS: "checks",
    S.REVIEW: "review",
    S.AWAITING_APPROVAL: "your approval",
}


async def overview(session: AsyncSession, now: datetime | None = None) -> dict[str, Any]:
    now = now or datetime.now(UTC)
    agents = (
        await session.scalars(select(Agent).where(Agent.enabled.is_(True)).order_by(Agent.id))
    ).all()
    projects = dict((await session.execute(select(Project.id, Project.name))).all())

    running = (
        await session.scalars(
            select(Run).where(Run.status == RunStatus.RUNNING).order_by(Run.id.desc())
        )
    ).all()
    running_by_agent: dict[int, Run] = {}
    for r in running:
        if r.agent_id is not None:
            running_by_agent.setdefault(r.agent_id, r)

    # Open tasks assigned to an agent (for waiting / blocked).
    open_tasks = (
        await session.scalars(
            select(Task)
            .where(Task.status.in_([*WAITING_FOR, S.BLOCKED]))
            .order_by(Task.updated_at.desc())
        )
    ).all()
    titles: dict[int, str] = {t.id: t.title for t in open_tasks}

    out_agents = []
    for a in agents:
        run = running_by_agent.get(a.id)
        current = None
        steps: list[dict[str, Any]] = []
        if run is not None:
            task = await session.get(Task, run.task_id) if run.task_id else None
            if task is not None:
                titles[task.id] = task.title
            current = {
                "run_id": run.id,
                "kind": run.kind,
                "task_id": run.task_id,
                "task_title": task.title if task else None,
                "project_id": run.project_id,
                "project_name": projects.get(run.project_id) if run.project_id else None,
                "model": run.model,
                "started_at": run.started_at,
                "tokens": _tokens(run),
            }
            rows = (
                await session.scalars(
                    select(RunStep)
                    .where(RunStep.run_id == run.id)
                    .order_by(RunStep.seq.desc())
                    .limit(20)
                )
            ).all()
            for st in reversed(rows):
                text = describe_step(st.type, st.tool_name, st.input_excerpt, st.output_excerpt)
                if text:
                    steps.append({"seq": st.seq, "text": text, "ts": st.ts})
            steps = steps[-LIVE_STEPS:]

        mine = [t for t in open_tasks if t.assigned_agent_id == a.id]
        blocked = next((t for t in mine if S(t.status) == S.BLOCKED), None)
        waiting = next((t for t in mine if S(t.status) in WAITING_FOR), None)
        if run is not None:
            status, focus, detail = "working", None, None
        elif blocked is not None:
            status, focus, detail = "blocked", blocked, blocked.blocked_reason
        elif waiting is not None:
            status, focus = "waiting", waiting
            detail = (
                "merging"
                if waiting.merge_approved_at and S(waiting.status) == S.AWAITING_APPROVAL
                else f"waiting for {WAITING_FOR[S(waiting.status)]}"
            )
        else:
            status, focus, detail = "idle", None, None

        recent_runs = (
            await session.scalars(
                select(Run)
                .where(Run.agent_id == a.id, Run.status != RunStatus.RUNNING)
                .order_by(Run.id.desc())
                .limit(RECENT_RUNS)
            )
        ).all()
        need = {r.task_id for r in recent_runs if r.task_id and r.task_id not in titles}
        if need:
            titles.update(
                dict(
                    (
                        await session.execute(select(Task.id, Task.title).where(Task.id.in_(need)))
                    ).all()
                )
            )
        out_agents.append(
            {
                "id": a.id,
                "key": a.key,
                "name": a.name,
                "status": status,
                "detail": detail,
                "focus_task": (
                    {
                        "task_id": focus.id,
                        "task_title": focus.title,
                        "project_id": focus.project_id,
                        "project_name": projects.get(focus.project_id),
                    }
                    if focus is not None
                    else None
                ),
                "current": current,
                "steps": steps,
                "recent": [
                    {
                        "run_id": r.id,
                        "kind": r.kind,
                        "task_id": r.task_id,
                        "task_title": titles.get(r.task_id) if r.task_id else None,
                        "status": r.status,
                        "verdict": (r.result or {}).get("status"),
                        "summary": str((r.result or {}).get("summary") or r.error or "")[:200],
                        "tokens": _tokens(r),
                        "duration_ms": r.duration_ms,
                        "finished_at": r.finished_at,
                    }
                    for r in recent_runs
                ],
            }
        )

    return {"agents": out_agents, "pipeline": await _pipeline(session, now, projects)}


async def _pipeline(
    session: AsyncSession, now: datetime, projects: dict[int, str]
) -> list[dict[str, Any]]:
    active = [S.READY, S.IN_PROGRESS, S.CHECKS, S.REVIEW, S.AWAITING_APPROVAL, S.BLOCKED]
    tasks = (
        await session.scalars(
            select(Task)
            .join(Project, Project.id == Task.project_id)
            .where(
                Project.deleted_at.is_(None),
                or_(
                    Task.status.in_(active),
                    and_(
                        Task.status.in_([S.DONE, S.FAILED]),
                        Task.updated_at >= now - RECENT_WINDOW,
                    ),
                ),
            )
            .order_by(Task.project_id, Task.updated_at.desc())
            .limit(MAX_PIPELINE_TASKS)
        )
    ).all()
    ids = [t.id for t in tasks]
    runs = (
        (
            await session.scalars(
                select(Run).where(Run.task_id.in_(ids)).order_by(Run.task_id, Run.id)
            )
        ).all()
        if ids
        else []
    )
    by_task: dict[int, list[Run]] = {}
    for r in runs:
        by_task.setdefault(r.task_id or 0, []).append(r)

    groups: dict[int, dict[str, Any]] = {}
    for t in tasks:
        rs = by_task.get(t.id, [])
        dev_running = any(r.kind == RunKind.DEV and r.status == RunStatus.RUNNING for r in rs)
        sec_running = any(r.kind == RunKind.SECURITY and r.status == RunStatus.RUNNING for r in rs)
        g = groups.setdefault(
            t.project_id,
            {"project_id": t.project_id, "project_name": projects.get(t.project_id), "tasks": []},
        )
        g["tasks"].append(
            {
                "id": t.id,
                "title": t.title,
                "status": t.status,
                "stages": stages(
                    t,
                    dev_running=dev_running,
                    security_running=sec_running,
                    has_merge=bool(t.merged_sha),
                ),
                "review_round": t.review_round,
                "check_attempts": t.check_attempts,
                "retries": t.provider_retries + sum((t.fail_count_by_model or {}).values()),
                "model": t.model_chosen,
                "assigned_agent_id": t.assigned_agent_id,
                "blocked_reason": t.blocked_reason,
                "updated_at": t.updated_at,
            }
        )
    return list(groups.values())
