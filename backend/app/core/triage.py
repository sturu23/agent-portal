"""CTO triage of blocked tasks (autonomy 2b): at most one triage run per task.

A task blocked by a real failure (agent stuck, same check error twice, review rejected in
all rounds, merge conflicts again, no model left) gets one short tool-less CTO run on a
summary of what happened. The CTO picks one of:

- rewrite:  new description / acceptance criteria, the task runs again
- reassign: another agent, the task runs again
- split:    2-4 smaller tasks replace it (its dependents wait for them instead)
- escalate: only a human can decide: an approval with the CTO's question
- raise_budget: the token budget ran out but the work is clearly progressing: +50%, once

A task stopped by its token budget may only be split, get its budget raised once, or be
escalated (a rewrite or reassign would stop again at once).

Config problems, environment errors, approval waits and my own cancels are never triaged.
Callers commit.
"""

import asyncio
import contextlib
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import approvals, dag, git_ops, planning, usage
from app.core import tasks as task_core
from app.core.events import emit
from app.core.goals import clip
from app.core.settings_store import get_setting
from app.db.enums import ApprovalKind, ProjectStatus, RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Project, Run, Task, TaskDependency

S = TaskStatus
MIN_SPLIT, MAX_SPLIT = 2, 4

TRIAGE_SYSTEM = (
    "You are the CTO unblocking a stuck task. You get a summary of what happened, no code. "
    "Pick the cheapest fix that can work. Return JSON only."
)
_TASKS_SCHEMA = planning.PLAN_SCHEMA["properties"]["tasks"]
TRIAGE_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done"]},
        "decision": {
            "type": "string",
            "enum": ["rewrite", "reassign", "split", "escalate", "raise_budget"],
        },
        "reason": {"type": "string"},
        "description": {"type": "string"},
        "acceptance_criteria": {"type": "array", "items": {"type": "string"}},
        "agent": {"type": "string"},
        "subtasks": _TASKS_SCHEMA,
        "question": {"type": "string"},
    },
    "required": ["status", "decision", "reason"],
}


async def pending(session: AsyncSession) -> list[int]:
    if not (await get_setting(session, "goals")).get("triage", True):
        return []
    q = (
        select(Task.id)
        .join(Project, Project.id == Task.project_id)
        .where(
            Task.status == S.BLOCKED,
            Task.needs_triage.is_(True),
            Task.triage_count == 0,
            Project.deleted_at.is_(None),
            Project.status == ProjectStatus.ACTIVE,
        )
        .order_by(Task.priority, Task.id)
    )
    return list((await session.scalars(q)).all())


async def build_prompt(session: AsyncSession, task: Task) -> str:
    agent = await session.get(Agent, task.assigned_agent_id) if task.assigned_agent_id else None
    run = await session.scalar(
        select(Run)
        .where(Run.task_id == task.id, Run.kind == RunKind.DEV, Run.status == RunStatus.SUCCEEDED)
        .order_by(Run.id.desc())
        .limit(1)
    )
    res = (run.result if run else None) or {}
    criteria = "\n".join(f"- {c}" for c in task.acceptance_criteria) or "- (none)"
    parts = [
        f"Task #{task.id}: {task.title} (agent: {agent.key if agent else 'none'}, "
        f"complexity {task.complexity}, risk {task.risk})\n"
        f"Description:\n{clip(task.description, 700) or '(none)'}\n"
        f"Acceptance criteria:\n{criteria}",
        f"Blocked at stage '{task.blocked_stage}': {clip(task.blocked_reason or '', 400)}",
    ]
    budget = usage.task_budget(task, await get_setting(session, "pipeline"))
    spent = await usage.task_tokens_spent(session, task.id)
    parts.append(
        f"Effective tokens used (cache reads at 10%): {spent / 1000:.0f}k"
        + (f" of a {budget / 1000:.0f}k budget" if budget else "")
        + (" (already raised once)" if task.token_budget else "")
    )
    if task.fail_count_by_model:
        parts.append(f"Failed runs by model: {task.fail_count_by_model}")
    if task.feedback:
        parts.append(f"Last feedback ({task.feedback_kind}):\n{clip(task.feedback, 900)}")
    if res:
        files = ", ".join((run.files_changed or [])[:8]) if run else ""
        parts.append(
            f"Last developer summary: {clip(str(res.get('summary') or ''), 300)}"
            + (f" (files: {files})" if files else "")
        )
    team = await planning.assignable_agents(session)
    parts.append(planning.team_text(team))
    parts.append(
        "Decide. `rewrite`: the brief was unclear or wrong; give a new `description` (and "
        "`acceptance_criteria`). `reassign`: wrong agent; give `agent`. `split`: too big; give "
        f"{MIN_SPLIT}-{MAX_SPLIT} `subtasks` in the plan format (keys s1, s2…, depends_on "
        "among them, one agent run each; s1 continues on this task's branch with its partial "
        "work, so make s1 finish what was started). `escalate`: only when a human decision is "
        "needed; "
        "give `question`. `reason`: one line. Be brief."
    )
    if over_budget(task):
        parts.append(
            "The token budget ran out: `split` (preferred) into smaller tasks; "
            "`raise_budget` (+50%, only once) only if the last summary shows clear progress "
            "toward done; otherwise `escalate` to ask me. No rewrite or reassign."
        )
    return "\n\n".join(parts)


def over_budget(task: Task) -> bool:
    return (task.blocked_reason or "").startswith(usage.BUDGET_REASON)


def _done(task: Task) -> None:
    task.triage_count = 1
    task.needs_triage = False
    task.dev_runs = 0  # the changed task gets its runs again (the next cap blocks for me)


async def _escalate(
    session: AsyncSession, task: Task, question: str, *, run_id: int | None
) -> None:
    _done(task)
    await approvals.request(
        session,
        ApprovalKind.BLOCKED,
        project_id=task.project_id,
        task_id=task.id,
        run_id=run_id,
        message=f"Task #{task.id} '{task.title}' needs your decision: {question[:300]}",
        payload={"blocked_reason": task.blocked_reason, "question": question},
    )


async def _keep_work(project: Project, task: Task) -> None:
    """Commit anything still uncommitted in the task's worktree before it is removed."""
    path = Path(task.worktree_path) if task.worktree_path else None
    if path is None or not await asyncio.to_thread(path.is_dir):
        return
    wt = git_ops.Worktree(path, task.branch, project.default_branch)
    # Not on its branch any more: nothing safe to keep.
    with contextlib.suppress(git_ops.RepoError):
        await git_ops.commit_all(wt, f"task #{task.id}: work in progress (before split)")


async def _rewire_dependents(session: AsyncSession, task: Task, created: list[int]) -> None:
    """Tasks that waited for `task` wait for the split's final pieces instead."""
    inner = set(
        (
            await session.scalars(
                select(TaskDependency.depends_on_id).where(TaskDependency.task_id.in_(created))
            )
        ).all()
    )
    leaves = [i for i in created if i not in inner]
    for dep in await dag.dependents(session, task.id):
        keep = [i for i in await dag.dependency_ids(session, dep.id) if i != task.id]
        await dag.set_dependencies(session, dep, [*keep, *leaves])


async def apply_decision(
    session: AsyncSession,
    task: Task,
    project: Project,
    result: dict[str, Any],
    *,
    run_id: int | None,
) -> str:
    """Carry out the CTO's decision. Returns the decision actually applied."""
    decision, reason = str(result.get("decision")), str(result.get("reason") or "")[:300]
    agents = {a.key: a.id for a in await planning.assignable_agents(session)}
    old_feedback = clip(task.feedback or task.blocked_reason or "", 700)

    if over_budget(task) and decision in ("rewrite", "reassign"):
        result = {"question": f"the token budget ran out and the CTO chose {decision} ({reason})"}
        decision = "escalate"

    if decision == "raise_budget":
        current = usage.task_budget(task, await get_setting(session, "pipeline"))
        if not over_budget(task) or task.token_budget or current is None:
            why = "already raised once" if task.token_budget else "the budget was not the problem"
            decision, result = "escalate", {"question": f"more tokens asked ({why}): {reason}"}
        else:
            task.token_budget = int(current * 1.5)
            task.feedback_kind = "triage"
            task.feedback = (
                f"The CTO raised this task's token budget to {task.token_budget / 1000:.0f}k "
                f"({reason}). Your earlier work is on this branch: finish what is left, do not "
                "redo it."
            )
            _done(task)
            await task_core.schedule_task(session, task, actor="cto")
            result = {**result, "token_budget": task.token_budget}

    if decision in ("rewrite", "reassign"):
        asked = decision
        if decision == "rewrite" and str(result.get("description") or "").strip():
            task.description = str(result["description"]).strip()
            if result.get("acceptance_criteria"):
                task.acceptance_criteria = [str(c) for c in result["acceptance_criteria"]][:10]
        elif decision == "reassign" and result.get("agent") in agents:
            agent_id = agents[result["agent"]]
            if agent_id == task.assigned_agent_id:
                decision = "escalate"
                result = {"question": f"the CTO wanted the same agent again ({reason})"}
            else:
                task.assigned_agent_id = agent_id
        else:
            decision = "escalate"
            result = {"question": f"the CTO's {asked} had no usable content ({reason})"}
        if decision != "escalate":
            task.feedback_kind = "triage"
            task.feedback = (
                f"The CTO changed this task ({reason}). What went wrong before: {old_feedback}"
            )
            _done(task)
            await task_core.schedule_task(session, task, actor="cto")

    elif decision == "split":
        web = planning.web_agent_keys(await planning.assignable_agents(session))
        data = planning.follow_up_data(result.get("subtasks"), MAX_SPLIT, web)
        await planning.ask_for_web(
            session, data["needs_web"], project_id=project.id, task_id=task.id
        )
        problems = planning.validate(data, set(agents), set(web))
        if problems or len(data["tasks"]) < MIN_SPLIT:
            decision = "escalate"
            result = {
                "question": f"the CTO's split was unusable ({'; '.join(problems) or 'too few parts'})"
            }
        else:
            created = await planning.create_tasks(
                session, data, agents, project_id=project.id, plan_id=task.plan_id
            )
            for tid in created:
                sub = await task_core.get_task(session, tid)
                sub.parent_task_id, sub.triage_count = task.id, 1  # pieces are not triaged again
            if created and task.branch:
                # The first piece continues on the stopped task's branch: its partial work
                # (committed when the run was stopped) is not thrown away.
                await _keep_work(project, task)
                first = await task_core.get_task(session, created[0])
                first.branch = task.branch
                first.feedback_kind = "stopped"
                first.feedback = (
                    f"This task continues task #{task.id} ('{task.title}'), split by the CTO. "
                    "Its partial work is already on this branch: keep what fits this task, "
                    "finish only what is left."
                )
            if not created:
                decision = "escalate"
                result = {"question": "the CTO's split only repeated existing tasks"}
            else:
                await _rewire_dependents(session, task, created)
                _done(task)
                task.scheduled = False
                task_core.change_status(
                    session,
                    task,
                    S.CANCELLED,
                    actor="cto",
                    reason=f"split into {', '.join(f'#{i}' for i in created)}",
                )
                if task.worktree_path:  # the partial work stays on its branch
                    await git_ops.remove_worktree(project.repo_path, Path(task.worktree_path))
                    task.worktree_path = None
                result = {**result, "created": created}

    if decision not in ("rewrite", "reassign", "split", "raise_budget"):
        decision = "escalate"
        await _escalate(
            session,
            task,
            str(result.get("question") or result.get("reason") or reason or "needs a decision"),
            run_id=run_id,
        )
    emit(
        session,
        "task.triaged",
        actor="cto",
        project_id=project.id,
        task_id=task.id,
        run_id=run_id,
        message=f"CTO triage of task #{task.id}: {decision}" + (f" — {reason}" if reason else ""),
        data={"decision": decision, "created": result.get("created", [])},
    )
    return decision


async def failed(session: AsyncSession, task: Task, error: str, *, run_id: int | None) -> None:
    """The triage run itself failed: leave the task to me (never retried: max 1 per task)."""
    _done(task)
    emit(
        session,
        "task.triage_failed",
        actor="cto",
        project_id=task.project_id,
        task_id=task.id,
        run_id=run_id,
        message=f"CTO triage of task #{task.id} failed ({error[:200]}); it stays blocked for you",
    )
