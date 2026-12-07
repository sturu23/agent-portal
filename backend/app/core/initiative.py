"""Own initiative: when the team is idle, the CTO may propose the next goal by itself.

Built to waste nothing. Code decides, without tokens, whether asking is worth it:
- switched on, and weekly Claude usage is below `initiative.max_weekly_pct`;
- at most `max_per_day` questions a day;
- the project has written goals and no unfinished work (a blocked task counts: it waits,
  except with `always`);
- I have looked at its demos (fewer than `max_unseen_demos` unread);
- main changed since the last answered question (never twice about the same code).

With `initiative.always` the team keeps working up to `max_weekly_pct`: no daily limit, no
waiting for me to look at demos, the CTO must always propose the next step that develops the
product (new features that fit it included), and the same code is asked about again after
`SAME_CODE_WAIT`. A stuck task or goal then waits for me without stopping the rest, until
`MAX_STUCK` tasks are stuck.

The CTO also sees the app (screenshots from the last demo, no tokens to make them), under
three rules: only when the interface changed since it last looked; design work only for what
is plainly broken, never taste; and after one design goal it does not look again until I say
something (demo feedback, a goal or a quick change).

Then one short CTO run (it may only read those pictures) answers `nothing` or a goal with its tasks (no second planning
run). Such goals get the usual checks, review and smoke check, but no CTO verification and
no follow-up rounds. Callers commit.
"""

import hashlib
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import func, not_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import demos, git_ops, planning, usage
from app.core.errors import Invalid
from app.core.events import emit
from app.core.settings_store import get_setting
from app.db.enums import DemoStatus, PlanStatus, ProjectStatus, RunStatus, TaskStatus
from app.db.models import Demo, Event, Plan, Project, Run, Task

S, P = TaskStatus, PlanStatus
ASKED = "initiative.asked"
# `approved` is not listed: its unfinished work shows up as open tasks.
BUSY_PLANS = (P.QUEUED, P.PLANNING, P.PENDING_APPROVAL, P.SMOKE, P.VERIFYING, P.NEEDS_INPUT)
GOALS_CHARS = 1500
HISTORY = 20
PROPOSED = "initiative.proposed"
MAX_SHOTS = 2
MAX_STUCK = 5  # `always` mode: blocked tasks piling up stop it
SAME_CODE_WAIT = timedelta(hours=2)  # `always` mode only
LOOK_RULE = (
    "Pictures of the app's first page are in your folder: {names}. Read each once. A design "
    "problem counts only if any user would call it broken (overlap, cut off, unreadable, "
    "misaligned, unstyled, an error on screen), never because it could look nicer. Set "
    "`design` true for such a goal."
)
BLIND_RULE = "You cannot see the app this time: propose no design or layout changes."

SYSTEM = (
    "You are the CTO. The team is idle. Decide whether one more piece of work is worth its "
    "cost to the product's user. Saying `nothing` is a good answer. Return JSON only."
)
KEEP_GOING_SYSTEM = (
    "You are the CTO. The team is idle and the product must keep developing. Always pick the "
    "next step that makes it better for its user. Return JSON only."
)
PICKY_RULE = (
    "Verdict `propose` only for something a user would notice: a real bug or untested "
    "risk, an unmet part of the product goals, a clear usability or design problem. No "
    "refactoring, docs polish or features the goals do not ask for. Otherwise `nothing`. "
)
KEEP_GOING_RULE = (
    "Verdict is `propose`: a product is never finished. Take the most useful next step: first a "
    "real bug or an unmet part of the product goals, then reliability, tests of untested paths, "
    "usability, accessibility or speed, then a new feature that fits what the product is for. "
    "Nothing already done, no refactoring or docs polish for their own sake, and nothing that "
    "needs paid services, new accounts or secrets. "
)
SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done"]},
        "verdict": {"type": "string", "enum": ["propose", "nothing"]},
        "goal": {"type": "string"},
        "why": {"type": "string"},
        "design": {"type": "boolean"},
        "tasks": planning.PLAN_SCHEMA["properties"]["tasks"],
    },
    "required": ["status", "verdict", "why"],
}


KEEP_GOING_SCHEMA: dict[str, Any] = {
    **SCHEMA,
    "properties": {**SCHEMA["properties"], "verdict": {"type": "string", "enum": ["propose"]}},
    "required": ["status", "verdict", "why", "goal", "tasks"],
}


def _clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


async def weekly_used_pct(session: AsyncSession) -> float | None:
    """Last known 7-day usage; 0 once that window has reset; None if never reported."""
    account = await usage.claude_account(session)
    seen = ((account.meta if account else None) or {}).get("usage") or {}
    resets = seen.get("seven_day_resets_at")
    if resets and datetime.fromisoformat(resets) <= datetime.now(UTC):
        return 0.0
    pct = seen.get("seven_day_pct")
    return None if pct is None else float(pct)


async def _busy(session: AsyncSession, project_id: int, always: bool = False) -> bool:
    """Is there work going on? With `always`, what waits for me does not count: blocked tasks
    (and what depends on them) or a goal that asks me a question, up to `MAX_STUCK` tasks."""
    open_task = select(Task.id).where(
        Task.project_id == project_id,
        not_(Task.status.in_((S.DONE, S.CANCELLED, S.FAILED))),
        or_(Task.status != S.BACKLOG, Task.scheduled.is_(True)),
    )
    plans = BUSY_PLANS
    if always:
        stuck = await session.scalar(
            select(func.count(Task.id)).where(
                Task.project_id == project_id, Task.status == S.BLOCKED
            )
        )
        if int(stuck or 0) >= MAX_STUCK:
            return True
        # A blocked task the CTO still has to look at is work going on.
        open_task = select(Task.id).where(
            Task.project_id == project_id,
            or_(
                Task.status.in_((S.READY, S.IN_PROGRESS, S.CHECKS, S.REVIEW, S.AWAITING_APPROVAL)),
                Task.needs_triage.is_(True),
            ),
        )
        plans = tuple(p for p in BUSY_PLANS if p != P.NEEDS_INPUT)
    busy_plan = select(Plan.id).where(Plan.project_id == project_id, Plan.status.in_(plans))
    building_demo = select(Demo.id).where(
        Demo.project_id == project_id, Demo.status != DemoStatus.READY
    )
    for q in (open_task, busy_plan, building_demo):
        if await session.scalar(q.limit(1)) is not None:
            return True
    return False


async def head_sha(project: Project) -> str | None:
    try:
        return await git_ops.rev_parse(Path(project.repo_path), project.default_branch)
    except (git_ops.RepoError, OSError):
        return None


async def _design_waits(session: AsyncSession, project_id: int) -> bool:
    """I have said nothing since the team's last design goal."""
    proposed = await session.scalars(
        select(Event)
        .where(Event.project_id == project_id, Event.type == PROPOSED)
        .order_by(Event.id.desc())
    )
    last = next((e for e in proposed.all() if (e.data or {}).get("design")), None)
    if last is None:
        return False
    answered = select(Demo.id).where(Demo.project_id == project_id, Demo.feedback_at > last.ts)
    asked = select(Event.id).where(
        Event.project_id == project_id,
        Event.type.in_(("plan.queued", "quick.created")),
        Event.id > last.id,
    )
    for q in (answered, asked):
        if await session.scalar(q.limit(1)) is not None:
            return False
    return True


async def new_screens(session: AsyncSession, project_id: int) -> tuple[list[Path], str | None]:
    """(pictures, fingerprint) the CTO has not seen yet; ([], None) if there is nothing new,
    the pictures are older than the last finished task, or design waits for me."""
    nothing: tuple[list[Path], str | None] = ([], None)
    if await _design_waits(session, project_id):
        return nothing
    ready = await session.scalars(
        select(Demo)
        .where(Demo.project_id == project_id, Demo.status == DemoStatus.READY)
        .order_by(Demo.id.desc())
        .limit(5)
    )
    demo = next((d for d in ready.all() if (d.capture or {}).get("screenshots")), None)
    if demo is None:
        return nothing
    done_at = await session.scalar(
        select(func.max(Task.completed_at)).where(Task.project_id == project_id)
    )
    if done_at is not None and demo.ready_at is not None and done_at > demo.ready_at:
        return nothing
    folder = Path(str(demo.capture.get("dir") or demos.demo_dir(demo.id)))
    names = [str(s.get("file")) for s in demo.capture["screenshots"]]
    files = [folder / n for n in names if demos.SAFE_FILE.match(n) and (folder / n).is_file()]
    files = files[:MAX_SHOTS]
    if not files:
        return nothing
    mark = hashlib.sha256(b"".join(f.read_bytes() for f in files)).hexdigest()[:16]
    seen = await session.scalars(
        select(Event)
        .where(Event.project_id == project_id, Event.type == ASKED)
        .order_by(Event.id.desc())
        .limit(HISTORY)
    )
    for e in seen.all():
        if (e.data or {}).get("ui") == mark:
            run = await session.get(Run, e.run_id) if e.run_id else None
            if run is None or run.status == RunStatus.SUCCEEDED:
                return nothing
    return files, mark


async def _already_asked(session: AsyncSession, project_id: int, sha: str) -> bool:
    """The last question about this project was answered, main has not moved since and there
    is no new picture of the app to show."""
    last = await session.scalar(
        select(Event)
        .where(Event.project_id == project_id, Event.type == ASKED)
        .order_by(Event.id.desc())
        .limit(1)
    )
    if last is None or (last.data or {}).get("sha") != sha:
        return False
    if (await new_screens(session, project_id))[1] is not None:
        return False
    run = await session.get(Run, last.run_id) if last.run_id else None
    return run is None or run.status == RunStatus.SUCCEEDED  # a failed question may be retried


async def _asked_lately(session: AsyncSession, project_id: int, sha: str) -> bool:
    """Asked (in this mode) about this same code within `SAME_CODE_WAIT`, however it ended:
    no tight loop. Questions from before `always` was switched on do not count."""
    recent = await session.scalars(
        select(Event).where(
            Event.project_id == project_id,
            Event.type == ASKED,
            Event.ts > datetime.now(UTC) - SAME_CODE_WAIT,
        )
    )
    return any((e.data or {}).get("always") and e.data.get("sha") == sha for e in recent.all())


async def next_project(session: AsyncSession) -> tuple[int, str] | None:
    """(project_id, main sha) worth asking the CTO about now, or None. No tokens."""
    cfg = await get_setting(session, "initiative")
    if not cfg.get("enabled"):
        return None
    used = await weekly_used_pct(session)
    if used is None or used >= float(cfg.get("max_weekly_pct", 50)):
        return None
    always = bool(cfg.get("always"))
    asked_today = await session.scalar(
        select(func.count(Event.id)).where(Event.type == ASKED, Event.ts >= usage.local_day_start())
    )
    if not always and int(asked_today or 0) >= int(cfg.get("max_per_day", 2)):
        return None
    projects = await session.scalars(
        select(Project)
        .where(Project.deleted_at.is_(None), Project.status == ProjectStatus.ACTIVE)
        .order_by(Project.id)
    )
    max_unseen = int(cfg.get("max_unseen_demos", 2))
    for project in projects.all():
        if not (project.goals or "").strip() or await _busy(session, project.id, always):
            continue
        unseen = await session.scalar(
            select(func.count(Demo.id)).where(
                Demo.project_id == project.id,
                Demo.status == DemoStatus.READY,
                Demo.seen_at.is_(None),
            )
        )
        if not always and int(unseen or 0) >= max_unseen:
            continue
        sha = await head_sha(project)
        if sha is None:
            continue
        asked = _asked_lately if always else _already_asked
        if await asked(session, project.id, sha):
            continue
        return project.id, sha
    return None


async def build_prompt(
    session: AsyncSession, project: Project, pictures: list[str] | None = None
) -> str:
    done = await session.scalars(
        select(Task.title)
        .where(Task.project_id == project.id, Task.status == S.DONE)
        .order_by(Task.id.desc())
        .limit(HISTORY)
    )
    cfg = await get_setting(session, "initiative")
    always = bool(cfg.get("always"))
    plans = (
        await session.scalars(
            select(Plan)
            .where(Plan.project_id == project.id)
            .order_by(Plan.id.desc())
            .limit(HISTORY if always else 6)
        )
    ).all()
    feedback = await session.scalars(
        select(Demo.feedback)
        .where(Demo.project_id == project.id, Demo.feedback.is_not(None))
        .order_by(Demo.id.desc())
        .limit(3)
    )
    stuck = await session.scalars(
        select(Task.title).where(Task.project_id == project.id, Task.status == S.BLOCKED)
    )
    gaps = [g for p in plans for g in (p.verification or {}).get("gaps") or []]
    smoke = next((v["smoke"] for p in plans if (v := p.verification or {}).get("smoke")), None)

    def listed(title: str, items: list[str], n: int) -> str | None:
        return f"{title}:\n" + "\n".join(f"- {_clip(i, n)}" for i in items) if items else None

    tree = planning.repo_tree(Path(project.repo_path))
    parts = [
        f"Project: {project.name}",
        f"Product goals:\n{_clip(project.goals, GOALS_CHARS)}",
        f"Repository (top levels):\n{tree}",
        listed("Recently finished tasks", list(done.all()), 100),
        listed("Earlier goals (do not repeat)", [p.goal for p in plans], 160),
        listed("Stuck, waiting for me (do not redo)", list(stuck.all()), 100),
        listed("Known gaps", gaps[:8], 200),
        listed("What I said about demos (matters most)", [f for f in feedback.all() if f], 400),
        f"Last smoke check:\n{_clip(smoke, 500)}" if smoke else None,
        planning.team_text(await planning.assignable_agents(session)),
        LOOK_RULE.format(names=", ".join(pictures)) if pictures else BLIND_RULE,
        (KEEP_GOING_RULE if always else PICKY_RULE)
        + f"With `propose`: `goal` (one sentence) and at most {int(cfg.get('max_tasks', 3))} "
        "`tasks` in the plan format (keys i1, i2…, one agent run each, only the agents above, "
        f"milestone null, no review/merge tasks). {planning.CHECK_ONLY_RULE} "
        "Write `goal` and `why` in Georgian. Be brief.",
    ]
    return "\n\n".join(p for p in parts if p)


async def apply_answer(
    session: AsyncSession,
    project: Project,
    result: dict[str, Any],
    *,
    run_id: int,
    saw_app: bool = False,
) -> Plan | None:
    """Turn a `propose` answer into a plan with tasks. Anything unusable is just dropped:
    own initiative never asks me to repair it."""

    def note(kind: str, message: str, data: dict[str, Any] | None = None) -> None:
        emit(
            session,
            f"initiative.{kind}",
            actor="cto",
            project_id=project.id,
            run_id=run_id,
            message=message,
            data=data or {},
        )

    why = str(result.get("why") or "")
    if result.get("verdict") != "propose":
        note("nothing", f"{project.name}: nothing worth doing right now. {why[:300]}")
        return None
    goal = str(result.get("goal") or "").strip()
    design = bool(result.get("design"))
    if design and not saw_app:
        note("rejected", f"{project.name}: a design idea without seeing the app: {goal[:200]}")
        return None
    cfg = await get_setting(session, "initiative")
    team = await planning.assignable_agents(session)
    web = planning.web_agent_keys(team)
    data = planning.follow_up_data(result.get("tasks"), int(cfg.get("max_tasks", 3)), web)
    # A cut or dropped task may leave a dependency behind: validate() catches it.
    problems = planning.validate(data, {a.key for a in team}, set(web))
    if not goal or problems:
        note("rejected", f"{project.name}: unusable proposal ({'; '.join(problems)[:300]})")
        return None
    plan = Plan(
        project_id=project.id,
        goal=goal,
        status=P.PLANNING,
        revision=1,
        plan={**data, "summary": why[:1000]},
        run_id=run_id,
        verification={"initiative": True},
    )
    session.add(plan)
    await session.flush()
    note(
        "proposed",
        f"The team started on its own (plan #{plan.id}): {goal[:200]}",
        {"plan_id": plan.id, "design": design},
    )
    try:
        await planning.submit(session, plan, project)
    except Invalid as e:
        plan.status, plan.error = P.FAILED, str(e)[:1000]
    return plan
