"""Goal loop (autonomy 2a): an approved plan whose tasks are all closed is verified.

The CTO gets a short summary (task results, a diff size per task, the smoke report), no
tools and no files, and answers: `complete`, `follow_up` (new tasks) or `needs_human`.
Follow-ups are scheduled automatically, at most `goals.max_goal_rounds` times per plan;
then I decide. Everything here is code; the CTO run itself is `app.worker.verifier`.
Callers commit.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import exists, not_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import approvals, autopilot, demos, planning, smoke
from app.core.events import emit
from app.core.settings_store import get_setting
from app.db.enums import (
    ApprovalKind,
    PlanStatus,
    ProjectStatus,
    RunKind,
    RunStatus,
    TaskStatus,
)
from app.db.models import Agent, Approval, Plan, Project, Run, Task

S, P = TaskStatus, PlanStatus
CLOSED = (S.DONE, S.CANCELLED)
MAX_ATTEMPTS = 2  # provider failures before I am asked
SUMMARY_CHARS = 220
NOTES_CHARS = 300
FILES_SHOWN = 6

VERIFY_SYSTEM = (
    "You are the CTO checking whether a goal was met by the finished work. You get task "
    "results only (no code). Judge against the goal, not against perfection. Return JSON only."
)
_TASKS_SCHEMA = planning.PLAN_SCHEMA["properties"]["tasks"]
VERIFY_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done"]},
        "verdict": {"type": "string", "enum": ["complete", "follow_up", "needs_human"]},
        "summary": {"type": "string"},
        "gaps": {"type": "array", "items": {"type": "string"}},
        "question": {"type": "string"},
        "tasks": _TASKS_SCHEMA,
    },
    "required": ["status", "verdict", "summary"],
}


def diff_size(diff: str | None) -> tuple[int, int]:
    """(added, removed) lines of a unified diff."""
    add = rem = 0
    for line in (diff or "").splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            add += 1
        elif line.startswith("-") and not line.startswith("---"):
            rem += 1
    return add, rem


def clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


# --- Finding plans to verify --------------------------------------------------------------


async def mark_ready(session: AsyncSession) -> list[int]:
    """Approved plans whose tasks are all done/cancelled (and some done) -> verifying.

    With `goals.verify` off they are completed straight away. Returns the plan ids moved.
    """
    open_task = (
        select(Task.id)
        .where(Task.plan_id == Plan.id, not_(Task.status.in_(CLOSED)))
        .correlate(Plan)
    )
    done_task = (
        select(Task.id).where(Task.plan_id == Plan.id, Task.status == S.DONE).correlate(Plan)
    )
    q = (
        select(Plan)
        .join(Project, Project.id == Plan.project_id)
        .where(
            Plan.status == P.APPROVED,
            Project.deleted_at.is_(None),
            Project.status == ProjectStatus.ACTIVE,
            not_(exists(open_task)),
            exists(done_task),
        )
        .with_for_update(skip_locked=True, of=Plan)
    )
    verify = bool((await get_setting(session, "goals")).get("verify", True))
    smoke_cfg = await get_setting(session, "smoke")
    moved = []
    for plan in (await session.scalars(q)).all():
        project = await session.get(Project, plan.project_id)
        own = bool((plan.verification or {}).get("initiative"))  # no CTO check for these
        if project is not None and smoke.enabled(project.config or {}, smoke_cfg):
            plan.status = P.SMOKE
            emit(
                session,
                "goal.smoke_queued",
                actor="system",
                project_id=plan.project_id,
                message=f"All tasks of plan #{plan.id} are closed: QA smoke-checks the app",
                data={"plan_id": plan.id, "round": plan.rounds},
            )
        elif verify and not own:
            plan.status = P.VERIFYING
            emit(
                session,
                "goal.verifying",
                actor="system",
                project_id=plan.project_id,
                message=f"All tasks of plan #{plan.id} are closed: the CTO checks the goal",
                data={"plan_id": plan.id, "round": plan.rounds},
            )
        else:
            plan.status = P.COMPLETED
            emit(
                session,
                "goal.completed",
                actor="system",
                project_id=plan.project_id,
                message=f"Plan #{plan.id} finished (no CTO verification)",
                data={"plan_id": plan.id},
            )
            await demos.goal_completed(session, plan)
        moved.append(plan.id)
    return moved


async def smoke_plans(session: AsyncSession) -> list[int]:
    q = (
        select(Plan.id)
        .join(Project, Project.id == Plan.project_id)
        .where(
            Plan.status == P.SMOKE,
            Project.deleted_at.is_(None),
            Project.status == ProjectStatus.ACTIVE,
        )
        .order_by(Plan.id)
    )
    return list((await session.scalars(q)).all())


async def after_smoke(
    session: AsyncSession, plan: Plan, project: Project, report: smoke.SmokeReport
) -> None:
    """Store the smoke report; failures become fix tasks (a goal round), else on to the CTO."""
    cfg = await get_setting(session, "goals")
    v = dict(plan.verification or {})
    v["smoke"] = report.text() if report.ran else None  # "not run" is only an event
    v["capture"] = report.capture.to_json() if report.capture is not None else None
    plan.verification = v
    if report.ran and not report.passed:
        emit(
            session,
            "goal.smoke_failed",
            actor="qa",
            project_id=project.id,
            message=f"Smoke check of plan #{plan.id} failed: {report.text(400)}",
            data={"plan_id": plan.id},
        )
        agents = {a.key: a.id for a in await planning.assignable_agents(session)}
        if plan.rounds < int(cfg.get("max_goal_rounds", 2)) and agents:
            data = {
                "milestones": [],
                "tasks": smoke.fix_tasks(report, plan.rounds + 1, set(agents)),
            }
            created = await planning.create_tasks(
                session, data, agents, project_id=plan.project_id, plan_id=plan.id, actor="qa"
            )
            if created:
                plan.rounds += 1
                plan.status = P.APPROVED
                emit(
                    session,
                    "goal.follow_up",
                    actor="qa",
                    project_id=project.id,
                    message=f"Plan #{plan.id}: {len(created)} smoke fix tasks (round {plan.rounds})",
                    data={"plan_id": plan.id, "task_ids": created, "round": plan.rounds},
                )
                return
    else:
        emit(
            session,
            "goal.smoke_passed" if report.ran else "goal.smoke_skipped",
            actor="qa",
            project_id=project.id,
            message=f"Smoke check of plan #{plan.id}: " + (report.text(400) or "nothing to run"),
            data={"plan_id": plan.id},
        )
    # passed, nothing to run, or no rounds left: the CTO judges (it sees the smoke report)
    if bool(cfg.get("verify", True)) and not v.get("initiative"):
        plan.status = P.VERIFYING
    else:
        plan.status, plan.decided_at = P.COMPLETED, datetime.now(UTC)
        await demos.goal_completed(session, plan)


async def verifying_plans(session: AsyncSession) -> list[int]:
    q = (
        select(Plan.id)
        .join(Project, Project.id == Plan.project_id)
        .where(
            Plan.status == P.VERIFYING,
            Project.deleted_at.is_(None),
            Project.status == ProjectStatus.ACTIVE,
        )
        .order_by(Plan.id)
    )
    return list((await session.scalars(q)).all())


# --- The prompt -----------------------------------------------------------------------------


async def build_prompt(session: AsyncSession, plan: Plan) -> str:
    rows = (
        await session.execute(
            select(Task, Agent.key)
            .outerjoin(Agent, Agent.id == Task.assigned_agent_id)
            .where(Task.plan_id == plan.id)
            .order_by(Task.id)
        )
    ).all()
    lines = []
    for task, agent_key in rows:
        if S(task.status) == S.CANCELLED:
            lines.append(f"- #{task.id} [cancelled] {clip(task.title, 100)}")
            continue
        run = await session.scalar(
            select(Run)
            .where(
                Run.task_id == task.id,
                Run.kind == RunKind.DEV,
                Run.status == RunStatus.SUCCEEDED,
            )
            .order_by(Run.id.desc())
            .limit(1)
        )
        res = (run.result if run else None) or {}
        files = list(run.files_changed or []) if run else []
        add, rem = diff_size(run.diff if run else None)
        more = f" +{len(files) - FILES_SHOWN} more" if len(files) > FILES_SHOWN else ""
        notes = clip(str(res.get("knowledge_notes") or ""), NOTES_CHARS)
        lines.append(
            f"- #{task.id} [done] {clip(task.title, 100)} ({agent_key or '?'}): "
            f"{clip(str(res.get('summary') or ''), SUMMARY_CHARS)}"
            + (f" | notes: {notes}" if notes else "")
            + f" | {len(files)} files +{add}/-{rem}"
            + (f": {', '.join(files[:FILES_SHOWN])}{more}" if files else "")
        )
    v = plan.verification or {}
    parts = [
        f"Goal:\n{plan.goal}",
        f"Finished work (check {plan.rounds + 1}):\n" + "\n".join(lines),
    ]
    if v.get("smoke"):
        parts.append("Smoke check of the running app:\n" + clip(str(v["smoke"]), 800))
    if v.get("note"):
        parts.append(f"My note: {clip(str(v['note']), 500)}")
    if v.get("history"):
        parts.append(
            "Gaps you already followed up in earlier rounds:\n"
            + "\n".join(f"- {clip(g, 160)}" for g in v["history"][-6:])
        )
    parts.append(planning.team_text(await planning.assignable_agents(session)))
    parts.append(
        "Verdict: `complete` if the goal is met (small polish is not a gap); `follow_up` only "
        "for concrete missing pieces, with `tasks` in the plan format (keys f1, f2…, depends_on "
        "among them, one agent run each, only the agents above, milestone null, no "
        "review/merge tasks); `needs_human` only when a "
        "decision is needed that you cannot make, with `question`. `gaps` lists what is "
        "missing. Be brief."
    )
    return "\n\n".join(parts)


# --- Applying the verdict -------------------------------------------------------------------


async def _needs_input(
    session: AsyncSession,
    plan: Plan,
    project: Project,
    message: str,
    *,
    run_id: int | None,
    limit: bool = False,
) -> None:
    """Ask me about the goal. With autopilot on only the round limit (`limit`) asks; any other
    open question is settled: the goal completes with the question noted."""
    if not limit and await autopilot.enabled(session):
        v = dict(plan.verification or {})
        v["autopilot"] = message[:1000]
        plan.verification = v
        plan.status, plan.decided_at, plan.error = P.COMPLETED, datetime.now(UTC), None
        emit(
            session,
            "goal.completed",
            actor="system",
            project_id=project.id,
            run_id=run_id,
            message=f"Plan #{plan.id} completed on autopilot (not asking you): {message[:200]}",
            data={"plan_id": plan.id, "autopilot": True},
        )
        await demos.goal_completed(session, plan)
        return
    plan.status = P.NEEDS_INPUT
    plan.error = message[:1000]
    await approvals.request(
        session,
        ApprovalKind.BLOCKED,
        project_id=project.id,
        plan_id=plan.id,
        run_id=run_id,
        message=f"Goal '{plan.goal[:80]}': {message[:300]}",
        payload={"plan_id": plan.id, "gaps": (plan.verification or {}).get("gaps", [])},
    )
    emit(
        session,
        "goal.needs_input",
        actor="cto",
        project_id=project.id,
        run_id=run_id,
        message=f"Plan #{plan.id} needs your decision: {message[:200]}",
        data={"plan_id": plan.id},
    )


async def apply_verdict(
    session: AsyncSession,
    plan: Plan,
    project: Project,
    result: dict[str, Any],
    *,
    run_id: int | None,
) -> None:
    cfg = await get_setting(session, "goals")
    max_rounds = int(cfg.get("max_goal_rounds", 2))
    max_tasks = int(cfg.get("max_follow_up_tasks", 6))
    verdict = result.get("verdict")
    gaps = [str(g)[:300] for g in result.get("gaps") or []][:10]
    old = plan.verification or {}
    plan.verification = {
        **{k: v for k, v in old.items() if k in ("smoke", "capture")},
        "verdict": verdict,
        "summary": str(result.get("summary") or "")[:1000],
        "gaps": gaps,
        "history": [*old.get("history", []), *gaps][-12:],
        "at": datetime.now(UTC).isoformat(),
    }
    plan.error = None

    if verdict == "complete":
        plan.status, plan.decided_at = P.COMPLETED, datetime.now(UTC)
        emit(
            session,
            "goal.completed",
            actor="cto",
            project_id=project.id,
            run_id=run_id,
            message=f"Goal of plan #{plan.id} is met: {plan.verification['summary'][:200]}",
            data={"plan_id": plan.id, "rounds": plan.rounds},
        )
        await demos.goal_completed(session, plan)
        return
    if verdict == "needs_human":
        question = str(result.get("question") or result.get("summary") or "needs a decision")
        await _needs_input(session, plan, project, question, run_id=run_id)
        return
    if verdict != "follow_up":
        await _needs_input(session, plan, project, f"unknown verdict {verdict!r}", run_id=run_id)
        return

    if plan.rounds >= max_rounds:
        await _needs_input(
            session,
            plan,
            project,
            f"still not complete after {plan.rounds} follow-up rounds: " + "; ".join(gaps)[:400],
            run_id=run_id,
            limit=True,
        )
        return
    team = await planning.assignable_agents(session)
    web = planning.web_agent_keys(team)
    data = planning.follow_up_data(result.get("tasks"), max_tasks, web)
    await planning.ask_for_web(session, data["needs_web"], project_id=project.id, plan_id=plan.id)
    agents = {a.key: a.id for a in team}
    problems = planning.validate(data, set(agents), set(web))
    if problems:
        msg = "invalid follow-up tasks: " + "; ".join(problems)
        await _needs_input(session, plan, project, msg, run_id=run_id)
        return
    created = await planning.create_tasks(
        session, data, agents, project_id=plan.project_id, plan_id=plan.id
    )
    plan.rounds += 1
    plan.status = P.APPROVED
    emit(
        session,
        "goal.follow_up",
        actor="cto",
        project_id=project.id,
        run_id=run_id,
        message=f"Plan #{plan.id}: {len(created)} follow-up tasks (round {plan.rounds}): "
        + "; ".join(gaps)[:300],
        data={"plan_id": plan.id, "task_ids": created, "round": plan.rounds},
    )


async def verification_failed(
    session: AsyncSession, plan: Plan, project: Project, error: str, *, run_id: int | None
) -> None:
    """The verification run failed (provider error, bad output): retry once, then ask me."""
    v = dict(plan.verification or {})
    v["attempts"] = int(v.get("attempts", 0)) + 1
    plan.verification = v
    if v["attempts"] >= MAX_ATTEMPTS:
        msg = f"verification failed: {error[:300]}"
        await _needs_input(session, plan, project, msg, run_id=run_id)


async def on_decision(
    session: AsyncSession, ap: Approval, *, approve: bool, note: str | None
) -> None:
    """My answer to a `needs_input` plan: approve = accept the goal as met; reject (with a
    note) = one more CTO check that takes my note into account."""
    plan = await session.get(Plan, ap.plan_id, with_for_update=True) if ap.plan_id else None
    if plan is None or plan.status != P.NEEDS_INPUT:
        return
    if approve:
        plan.status, plan.decided_at, plan.error = P.COMPLETED, datetime.now(UTC), None
        emit(
            session,
            "goal.completed",
            actor="user",
            project_id=plan.project_id,
            message=f"Plan #{plan.id} accepted as complete",
            data={"plan_id": plan.id},
        )
        await demos.goal_completed(session, plan)
        return
    v = dict(plan.verification or {})
    v.update(note=note or "", attempts=0)
    plan.verification = v
    plan.rounds = max(0, plan.rounds - 1)  # my note buys one more round
    plan.status, plan.error = P.VERIFYING, None
    emit(
        session,
        "goal.verifying",
        actor="user",
        project_id=plan.project_id,
        message=f"Plan #{plan.id}: CTO checks again" + (f" with your note: {note}" if note else ""),
        data={"plan_id": plan.id},
    )
