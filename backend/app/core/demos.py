"""Demo checkpoints: show me what a finished milestone or goal built.

A demo is created when a goal is completed (after its smoke check and the CTO's check) or
when all tasks of a milestone are done while the rest of the goal is still being built
(that demo gets its own smoke run). A demo collects, without reading the repo:
- a short summary in Georgian (Haiku, from task results and knowledge notes),
- screenshots of the main pages and API examples (from the smoke run, `smoke.Capture`),
- check, test and smoke results.
My feedback on a demo becomes follow-up tasks via the CTO (a goal round). The live preview
is started by the worker (`app.worker.previewer`); here are only the state changes.
Callers commit.
"""

import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import exists, not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core import planning, smoke
from app.core.errors import Conflict, Invalid
from app.core.events import emit
from app.core.settings_store import get_setting
from app.db.enums import (
    DemoStatus,
    MilestoneStatus,
    PlanStatus,
    ProjectStatus,
    RunKind,
    RunStatus,
    TaskStatus,
)
from app.db.models import Agent, Demo, Event, Milestone, Plan, Project, Run, Task

S = TaskStatus
CLOSED = (S.DONE, S.CANCELLED)
GOAL, MILESTONE = "goal", "milestone"
SUMMARY_CHARS = 260
NOTES_CHARS = 300
MAX_TASKS_IN_PROMPT = 30
FEEDBACK_MAX_CHARS = 4000
# Preview states. The API asks (requested / stop_requested); the worker does the rest.
PREVIEW_LIVE = ("requested", "starting", "running")

# Georgian script costs many tokens per word: room for the answer, while the word limit stays.
SUMMARY_MAX_OUTPUT_TOKENS = 4000
SUMMARY_SYSTEM = (
    "You write short demo notes for the product owner, in Georgian. From the task results, "
    "say what was built and how to use it (pages, buttons, endpoints). Plain sentences, "
    "no code, no markdown headings, no lists. Respect the word limit strictly: a longer "
    "summary is cut off. Return JSON only."
)
SUMMARY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done"]},
        "summary": {"type": "string"},
    },
    "required": ["status", "summary"],
}
FEEDBACK_SYSTEM = (
    "You are the CTO. The product owner looked at a demo of finished work and gave feedback. "
    "Turn it into the smallest set of concrete follow-up tasks. You get task results only "
    "(no code). Return JSON only."
)
FEEDBACK_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done"]},
        "summary": {"type": "string"},
        "tasks": planning.PLAN_SCHEMA["properties"]["tasks"],
    },
    "required": ["status", "summary", "tasks"],
}


def clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


def trim_words(text: str, max_words: int) -> str:
    words = (text or "").split()
    return " ".join(words) if len(words) <= max_words else " ".join(words[:max_words]) + " …"


def demos_root() -> Path:
    return get_settings().resolve_path(get_settings().run_dir) / "demos"


def demo_dir(demo_id: int) -> Path:
    return demos_root() / str(demo_id)


def plan_capture_dir(plan_id: int) -> Path:
    """Where a goal's smoke run puts its screenshots (moved into the demo when it is made)."""
    return demos_root() / f"plan-{plan_id}"


async def settings(session: AsyncSession) -> dict[str, Any]:
    return await get_setting(session, "demos")


def capture_for(cfg: dict[str, Any], directory: Path) -> smoke.Capture | None:
    if not cfg.get("enabled", True):
        return None
    return smoke.Capture(dir=directory, max_screenshots=int(cfg.get("max_screenshots", 6)))


OWN_DEMO_EVERY = timedelta(hours=24)

# --- Creating demos ------------------------------------------------------------------------------


def _created(session: AsyncSession, demo: Demo) -> None:
    emit(
        session,
        "demo.building",
        actor="system",
        project_id=demo.project_id,
        message=f"Preparing a demo of {demo.kind} '{clip(demo.title, 80)}'",
        data={"demo_id": demo.id, "plan_id": demo.plan_id, "milestone_id": demo.milestone_id},
    )


async def goal_completed(session: AsyncSession, plan: Plan) -> Demo | None:
    """The goal of `plan` is met: make its demo from the last smoke run (no new run).

    The team's own goals (`initiative`) finish many times a day, so they get a demo only if
    the project had none within `OWN_DEMO_EVERY`."""
    if not (await settings(session)).get("enabled", True):
        return None
    v = plan.verification or {}
    if v.get("initiative"):
        recent = select(Demo.id).where(
            Demo.project_id == plan.project_id,
            Demo.created_at > datetime.now(UTC) - OWN_DEMO_EVERY,
        )
        if await session.scalar(recent.limit(1)) is not None:
            return None
    demo = Demo(
        project_id=plan.project_id,
        plan_id=plan.id,
        kind=GOAL,
        title=clip(plan.goal, 300),
        status=DemoStatus.BUILDING,
        round=plan.rounds,
        capture=dict(v.get("capture") or {}),
        results={"smoke": v.get("smoke")},
        preview={},
    )
    session.add(demo)
    await session.flush()
    _created(session, demo)
    return demo


async def mark_milestones(session: AsyncSession) -> list[int]:
    """Milestones whose tasks are all closed (some done) -> `done`, with a demo if the rest of
    their goal is still being built (the goal's own demo covers the last milestone).
    Returns the ids of the milestones marked done."""
    open_task = select(Task.id).where(
        Task.milestone_id == Milestone.id, not_(Task.status.in_(CLOSED))
    )
    done_task = select(Task.id).where(Task.milestone_id == Milestone.id, Task.status == S.DONE)
    q = (
        select(Milestone)
        .join(Project, Project.id == Milestone.project_id)
        .where(
            Milestone.status != MilestoneStatus.DONE,
            Project.deleted_at.is_(None),
            Project.status == ProjectStatus.ACTIVE,
            not_(exists(open_task.correlate(Milestone))),
            exists(done_task.correlate(Milestone)),
        )
        .with_for_update(skip_locked=True, of=Milestone)
    )
    cfg = await settings(session)
    marked = []
    for ms in (await session.scalars(q)).all():
        ms.status = MilestoneStatus.DONE
        marked.append(ms.id)
        emit(
            session,
            "milestone.done",
            actor="system",
            project_id=ms.project_id,
            message=f"Milestone '{clip(ms.title, 80)}' is done",
            data={"milestone_id": ms.id},
        )
        plan_id = await session.scalar(
            select(Task.plan_id).where(Task.milestone_id == ms.id, Task.plan_id.is_not(None))
        )
        plan = await session.get(Plan, plan_id) if plan_id else None
        if plan is None or plan.status != PlanStatus.APPROVED or not cfg.get("enabled", True):
            continue
        rest_open = await session.scalar(
            select(Task.id).where(Task.plan_id == plan.id, not_(Task.status.in_(CLOSED))).limit(1)
        )
        if rest_open is None:
            continue  # the whole goal is finishing: its demo comes after the smoke check
        project = await session.get(Project, ms.project_id)
        use_smoke = project is not None and smoke.enabled(
            project.config or {}, await get_setting(session, "smoke")
        )
        demo = Demo(
            project_id=ms.project_id,
            plan_id=plan.id,
            milestone_id=ms.id,
            kind=MILESTONE,
            title=clip(ms.title, 300),
            status=DemoStatus.SMOKE if use_smoke else DemoStatus.BUILDING,
            round=plan.rounds,
            capture={},
            results={},
            preview={},
        )
        session.add(demo)
        await session.flush()
        _created(session, demo)
    return marked


async def pending(session: AsyncSession) -> list[int]:
    """Demos the worker still has to prepare (smoke run and/or summary)."""
    q = (
        select(Demo.id)
        .join(Project, Project.id == Demo.project_id)
        .where(
            Demo.status.in_([DemoStatus.SMOKE, DemoStatus.BUILDING]),
            Project.deleted_at.is_(None),
        )
        .order_by(Demo.id)
    )
    return list((await session.scalars(q)).all())


# --- Content ---------------------------------------------------------------------------------


async def demo_tasks(session: AsyncSession, demo: Demo) -> list[tuple[Task, str | None]]:
    q = select(Task, Agent.key).outerjoin(Agent, Agent.id == Task.assigned_agent_id)
    if demo.kind == MILESTONE and demo.milestone_id is not None:
        q = q.where(Task.milestone_id == demo.milestone_id)
    elif demo.plan_id is not None:
        q = q.where(Task.plan_id == demo.plan_id)
    else:
        return []
    rows = (await session.execute(q.where(Task.status == S.DONE).order_by(Task.id))).all()
    return [(t, k) for t, k in rows]


async def _last_dev_result(session: AsyncSession, task_id: int) -> dict[str, Any]:
    run = await session.scalar(
        select(Run)
        .where(Run.task_id == task_id, Run.kind == RunKind.DEV, Run.status == RunStatus.SUCCEEDED)
        .order_by(Run.id.desc())
        .limit(1)
    )
    return (run.result if run else None) or {}


async def collect_results(session: AsyncSession, demo: Demo) -> dict[str, Any]:
    """Per task: the last check results (tests are the checks named *test*), plus smoke."""
    out = []
    for task, agent_key in await demo_tasks(session, demo):
        ev = await session.scalar(
            select(Event)
            .where(Event.task_id == task.id, Event.type.in_(["checks.passed", "checks.failed"]))
            .order_by(Event.id.desc())
            .limit(1)
        )
        checks = [
            {
                "name": str(r.get("name")),
                "kind": "test" if "test" in str(r.get("name", "")).lower() else "check",
                "passed": bool(r.get("passed")),
                "note": str(r.get("note") or ""),
            }
            for r in ((ev.data or {}).get("results") or [] if ev else [])
        ]
        out.append({"id": task.id, "title": task.title, "agent": agent_key, "checks": checks})
    return {**(demo.results or {}), "tasks": out}


async def summary_prompt(session: AsyncSession, demo: Demo) -> str:
    lines = []
    for task, agent_key in (await demo_tasks(session, demo))[:MAX_TASKS_IN_PROMPT]:
        res = await _last_dev_result(session, task.id)
        notes = clip(str(res.get("knowledge_notes") or ""), NOTES_CHARS)
        lines.append(
            f"- {clip(task.title, 100)} ({agent_key or '?'}): "
            f"{clip(str(res.get('summary') or ''), SUMMARY_CHARS)}"
            + (f" | notes: {notes}" if notes else "")
        )
    cap = demo.capture or {}
    parts = [
        f"{'Goal' if demo.kind == GOAL else 'Milestone'}: {demo.title}",
        "Finished tasks:\n" + ("\n".join(lines) or "- (none)"),
    ]
    pages = [s.get("path") for s in cap.get("screenshots") or []]
    if pages:
        parts.append("Pages: " + ", ".join(str(p) for p in pages))
    endpoints = [f"{e.get('method')} {e.get('path')}" for e in cap.get("endpoints") or []]
    if endpoints:
        parts.append("API endpoints: " + ", ".join(endpoints[:25]))
    words = int((await settings(session)).get("summary_max_words", 150))
    parts.append(
        f"Write `summary` in Georgian, at most {words} words (strict maximum; aim for fewer). "
        "Do not repeat the task list."
    )
    return "\n\n".join(parts)


async def mark_ready(
    session: AsyncSession, demo: Demo, *, summary: str | None, error: str | None
) -> None:
    words = int((await settings(session)).get("summary_max_words", 150))
    first = demo.ready_at is None  # a regenerated demo does not pause the project again
    demo.summary = trim_words(summary, words) if summary else None
    demo.summary_error = error[:500] if error else None
    demo.status, demo.ready_at = DemoStatus.READY, datetime.now(UTC)
    demo.results = await collect_results(session, demo)
    emit(
        session,
        "demo.ready",
        actor="system",
        project_id=demo.project_id,
        message=f"Demo ready: {clip(demo.title, 100)}",
        data={"demo_id": demo.id, "kind": demo.kind, "plan_id": demo.plan_id},
    )
    project = await session.get(Project, demo.project_id)
    if (
        first
        and project is not None
        and project.status == ProjectStatus.ACTIVE
        and pause_after_demo(project.config or {})
    ):
        project.status = ProjectStatus.PAUSED
        demo.results = {**demo.results, "paused_project": True}
        emit(
            session,
            "project.paused",
            actor="system",
            project_id=project.id,
            message=f"{project.name} paused: waiting for your feedback on the demo",
            data={"demo_id": demo.id},
        )


def pause_after_demo(project_config: dict[str, Any]) -> bool:
    return bool((project_config.get("demo") or {}).get("pause_after_demo", False))


# --- My feedback -------------------------------------------------------------------------------


async def submit_feedback(session: AsyncSession, demo: Demo, text: str) -> None:
    """Empty text = "looks good, go on" (no CTO run). Resumes a project paused for this demo."""
    if demo.status != DemoStatus.READY:
        raise Invalid("the demo is not ready yet")
    if demo.feedback_state in ("queued", "processing"):
        raise Invalid("your previous feedback on this demo is still being processed")
    text = (text or "").strip()[:FEEDBACK_MAX_CHARS]
    demo.feedback, demo.feedback_at = text or None, datetime.now(UTC)
    if text:
        demo.feedback_state, demo.feedback_result = "queued", None
    else:
        demo.feedback_state = "done"
        demo.feedback_result = {"summary": "No changes requested", "task_ids": []}
    demo.seen_at = demo.seen_at or datetime.now(UTC)
    emit(
        session,
        "demo.feedback",
        actor="user",
        project_id=demo.project_id,
        message=f"Feedback on demo '{clip(demo.title, 80)}': "
        + (clip(text, 200) if text else "looks good, continue"),
        data={"demo_id": demo.id},
    )
    project = await session.get(Project, demo.project_id)
    if (
        project is not None
        and project.status == ProjectStatus.PAUSED
        and (demo.results or {}).get("paused_project")
    ):
        project.status = ProjectStatus.ACTIVE
        demo.results = {**demo.results, "paused_project": False}
        emit(
            session,
            "project.resumed",
            actor="user",
            project_id=project.id,
            message=f"{project.name} resumed after your demo feedback",
            data={"demo_id": demo.id},
        )


async def feedback_pending(session: AsyncSession) -> list[int]:
    q = (
        select(Demo.id)
        .join(Project, Project.id == Demo.project_id)
        .where(
            Demo.feedback_state == "queued",
            Project.deleted_at.is_(None),
            Project.status == ProjectStatus.ACTIVE,
        )
        .order_by(Demo.id)
    )
    return list((await session.scalars(q)).all())


async def rounds_left(session: AsyncSession, demo: Demo) -> tuple[Plan | None, int]:
    plan = await session.get(Plan, demo.plan_id) if demo.plan_id else None
    max_rounds = int((await get_setting(session, "goals")).get("max_goal_rounds", 2))
    return plan, max_rounds - (plan.rounds if plan else 0)


async def feedback_prompt(session: AsyncSession, demo: Demo) -> str:
    lines = []
    for task, agent_key in (await demo_tasks(session, demo))[:MAX_TASKS_IN_PROMPT]:
        res = await _last_dev_result(session, task.id)
        lines.append(
            f"- #{task.id} {clip(task.title, 100)} ({agent_key or '?'}): "
            f"{clip(str(res.get('summary') or ''), SUMMARY_CHARS)}"
        )
    plan = await session.get(Plan, demo.plan_id) if demo.plan_id else None
    parts = []
    if plan is not None and demo.kind == MILESTONE:
        parts.append(f"Goal: {clip(plan.goal, 1500)}")
    parts += [
        f"Demo of {'the goal' if demo.kind == GOAL else 'milestone'}: {demo.title}",
        "Built so far:\n" + ("\n".join(lines) or "- (none)"),
        f"My feedback:\n{demo.feedback}",
        planning.team_text(await planning.assignable_agents(session)),
        "Return `tasks` in the plan format (keys f1, f2…, depends_on among them, one agent run "
        "each, only the agents above, milestone null, no review/merge tasks) for what the "
        "feedback asks; none if it asks for nothing "
        "new. `summary`: one line on what you will change.",
    ]
    return "\n\n".join(parts)


async def apply_feedback(
    session: AsyncSession, demo: Demo, result: dict[str, Any], *, run_id: int | None
) -> None:
    max_tasks = int((await get_setting(session, "goals")).get("max_follow_up_tasks", 6))
    summary = clip(str(result.get("summary") or ""), 500)
    team = await planning.assignable_agents(session)
    web = planning.web_agent_keys(team)
    data = planning.follow_up_data(result.get("tasks"), max_tasks, web)
    await planning.ask_for_web(
        session, data["needs_web"], project_id=demo.project_id, plan_id=demo.plan_id
    )
    if not data["tasks"]:
        demo.feedback_state = "done"
        demo.feedback_result = {"summary": summary or "No changes needed", "task_ids": []}
        return
    agents = {a.key: a.id for a in team}
    problems = planning.validate(data, set(agents), set(web))
    if problems:
        demo.feedback_state = "failed"
        demo.feedback_result = {"error": "invalid tasks: " + "; ".join(problems)[:500]}
        return
    plan, left = await rounds_left(session, demo)
    if plan is not None and left <= 0:
        demo.feedback_state = "rejected"
        demo.feedback_result = {"error": round_limit_message(plan.rounds)}
        return
    created = await planning.create_tasks(
        session,
        data,
        agents,
        project_id=demo.project_id,
        plan_id=plan.id if plan else None,
        actor="cto",
    )
    if plan is not None:
        plan.rounds += 1
        if plan.status in (PlanStatus.COMPLETED, PlanStatus.NEEDS_INPUT):
            plan.status, plan.decided_at, plan.error = PlanStatus.APPROVED, None, None
    demo.feedback_state = "done"
    demo.feedback_result = {"summary": summary, "task_ids": created}
    emit(
        session,
        "demo.feedback_tasks",
        actor="cto",
        project_id=demo.project_id,
        run_id=run_id,
        message=f"Your demo feedback became {len(created)} tasks"
        + (f" (goal round {plan.rounds})" if plan else "")
        + (f": {summary}" if summary else ""),
        data={"demo_id": demo.id, "task_ids": created, "plan_id": demo.plan_id},
    )


def round_limit_message(rounds: int) -> str:
    return (
        f"This goal already used all its follow-up rounds ({rounds}). Raise "
        "goals.max_goal_rounds in Settings and send the feedback again, or give a new goal."
    )


def regenerate(session: AsyncSession, demo: Demo, *, screenshots: bool) -> None:
    """Write the summary again (Haiku); with `screenshots`, first start the app from main
    again for new screenshots and examples. The worker picks it up by status."""
    if demo.status != DemoStatus.READY:
        raise Conflict("this demo is still being prepared")
    demo.status = DemoStatus.SMOKE if screenshots else DemoStatus.BUILDING
    demo.summary_error, demo.seen_at = None, None
    what = "summary and screenshots" if screenshots else "summary"
    emit(
        session,
        "demo.regenerate_requested",
        actor="user",
        project_id=demo.project_id,
        message=f"Regenerating the {what} of demo '{clip(demo.title, 80)}'",
        data={"demo_id": demo.id, "screenshots": screenshots},
    )


# --- Live preview (requests; the worker runs it) ------------------------------------------------


def preview_state(demo: Demo) -> str:
    return str((demo.preview or {}).get("state") or "stopped")


def request_preview(session: AsyncSession, demo: Demo) -> None:
    if preview_state(demo) in PREVIEW_LIVE:
        return
    demo.preview = {"state": "requested", "requested_at": datetime.now(UTC).isoformat()}
    emit(
        session,
        "demo.preview_requested",
        actor="user",
        project_id=demo.project_id,
        message=f"Live preview requested for demo '{clip(demo.title, 80)}'",
        data={"demo_id": demo.id},
    )


def request_stop(session: AsyncSession, demo: Demo) -> None:
    state = preview_state(demo)
    if state == "requested":
        demo.preview = {**(demo.preview or {}), "state": "stopped"}
    elif state in ("starting", "running"):
        demo.preview = {**(demo.preview or {}), "state": "stop_requested"}
    else:
        return
    emit(
        session,
        "demo.preview_stop_requested",
        actor="user",
        project_id=demo.project_id,
        message=f"Stopping the live preview of demo '{clip(demo.title, 80)}'",
        data={"demo_id": demo.id},
    )


SAFE_FILE = re.compile(r"^[A-Za-z0-9._-]+\.png$")


def screenshot_path(demo: Demo, name: str) -> Path | None:
    """The file of one of the demo's screenshots (only names the demo lists)."""
    cap = demo.capture or {}
    if not SAFE_FILE.match(name) or name not in {
        s.get("file") for s in cap.get("screenshots") or []
    }:
        return None
    path = Path(str(cap.get("dir") or demo_dir(demo.id))) / name
    return path if path.is_file() else None
