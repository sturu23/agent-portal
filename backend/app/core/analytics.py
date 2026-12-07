"""Efficiency analytics, router statistics, project health and the daily standup (spec 5,
9.10). Everything is computed from stored runs, tasks and events: no model calls.

"Effective tokens" count cache reads at 10%, like task budgets.
"""

from collections import defaultdict
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import usage
from app.core.providers.base import CACHE_READ_DIVISOR
from app.core.settings_store import get_setting
from app.db.enums import ApprovalStatus, RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Approval, Milestone, Project, Run, Task

S = TaskStatus
MIN_RUNS_FOR_ADVICE = 5
CHEAPER = {"claude-opus-5-5": "claude-sonnet-5-5", "claude-sonnet-5-5": "claude-haiku-5-5"}
OVER = (RunStatus.FAILED, RunStatus.TIMEOUT)


def effective(run: Run) -> int:
    return (
        run.input_tokens
        + run.output_tokens
        + run.cache_write_tokens
        + run.cache_read_tokens // CACHE_READ_DIVISOR
    )


async def efficiency(session: AsyncSession, days: int = 30) -> dict[str, Any]:
    since = datetime.now(UTC) - timedelta(days=days)
    rows = (
        await session.execute(
            select(Run, Agent.key)
            .outerjoin(Agent, Agent.id == Run.agent_id)
            .where(Run.created_at >= since)
        )
    ).all()
    tasks = {t.id: t for t in (await session.scalars(select(Task))).all()}
    done = {t.id for t in tasks.values() if S(t.status) == S.DONE}

    per_task: dict[int, int] = defaultdict(int)
    per_kind: dict[int, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    groups: dict[str, dict[str, dict[str, int]]] = {
        "agent": defaultdict(lambda: defaultdict(int)),
        "model": defaultdict(lambda: defaultdict(int)),
    }
    context: dict[str, list[int]] = defaultdict(list)
    routes: dict[tuple[str, int, str], dict[str, int]] = defaultdict(lambda: defaultdict(int))
    total = wasted = cache_read = prompt_in = 0
    for run, agent_key in rows:
        used = effective(run)
        total += used
        cache_read += run.cache_read_tokens
        prompt_in += run.input_tokens + run.cache_read_tokens + run.cache_write_tokens
        task = tasks.get(run.task_id) if run.task_id else None
        dead = task is not None and S(task.status) in (S.BLOCKED, S.FAILED, S.CANCELLED)
        lost = used if run.status in OVER or dead else 0
        wasted += lost
        for name, key in (("agent", agent_key or "system"), ("model", run.model)):
            g = groups[name][key]
            g["runs"] += 1
            g["tokens"] += used
            g["wasted"] += lost
        if run.task_id:
            per_task[run.task_id] += used
            per_kind[run.task_id][str(run.kind)] += used
        if run.context_pack_sizes:
            context[agent_key or "system"].append(sum(run.context_pack_sizes.values()))
        ended = run.status in (RunStatus.SUCCEEDED, *OVER)
        if ended and run.kind == RunKind.DEV and task is not None and task.complexity:
            r = routes[(agent_key or "system", task.complexity, run.model)]
            r["runs"] += 1
            r["succeeded"] += run.status == RunStatus.SUCCEEDED
            r["tokens"] += used

    spent_on_done = sum(v for i, v in per_task.items() if i in done)
    done_recent = [
        t for t in tasks.values() if t.id in done and t.completed_at and t.completed_at >= since
    ]
    by_day: dict[str, int] = defaultdict(int)
    for t in done_recent:
        by_day[t.completed_at.astimezone().date().isoformat()] += 1
    top = sorted(per_task.items(), key=lambda kv: -kv[1])[:10]

    stats = [
        {"agent": a, "complexity": c, "model": m, **dict(v)} for (a, c, m), v in routes.items()
    ]
    advice = [
        f"{s['model']} succeeded {s['succeeded']}/{s['runs']} times on {s['agent']} tasks of "
        f"complexity {s['complexity']}: {CHEAPER[s['model']]} may be enough."
        for s in stats
        if s["model"] in CHEAPER
        and s["runs"] >= MIN_RUNS_FOR_ADVICE
        and s["succeeded"] / s["runs"] >= 0.9
    ]
    return {
        "days": days,
        "tokens": total,
        "wasted_tokens": wasted,
        "tasks_done": len(done_recent),
        "tokens_per_done_task": spent_on_done // len(done) if done else 0,
        "cache_hit_pct": round(100 * cache_read / prompt_in, 1) if prompt_in else 0.0,
        "review_rounds_per_task": (
            round(sum(t.review_round for t in done_recent) / len(done_recent), 2)
            if done_recent
            else 0.0
        ),
        "by_agent": [{"name": k, **dict(v)} for k, v in sorted(groups["agent"].items())],
        "by_model": [{"name": k, **dict(v)} for k, v in sorted(groups["model"].items())],
        "context_by_agent": [
            {"name": k, "tokens": sum(v) // len(v)} for k, v in sorted(context.items())
        ],
        "done_by_day": [{"day": d, "tasks": n} for d, n in sorted(by_day.items())],
        "top_tasks": [
            {
                "id": i,
                "title": tasks[i].title if i in tasks else "?",
                "tokens": v,
                "by_kind": dict(per_kind[i]),
            }
            for i, v in top
        ],
        "router": sorted(stats, key=lambda s: (s["agent"], s["complexity"], s["model"])),
        "advice": advice,
    }


async def overview(session: AsyncSession) -> dict[str, Any]:
    """Per project: health, progress and what happened in the last day (the standup)."""
    weights = (await get_setting(session, "health")).get("weights") or {}
    now = datetime.now(UTC)
    day_ago, week_ago = now - timedelta(days=1), now - timedelta(days=7)
    projects = (
        await session.scalars(
            select(Project).where(Project.deleted_at.is_(None)).order_by(Project.id)
        )
    ).all()
    out = []
    for p in projects:
        tasks = (await session.scalars(select(Task).where(Task.project_id == p.id))).all()
        live = [t for t in tasks if S(t.status) != S.CANCELLED]
        count = defaultdict(int)
        for t in live:
            count[S(t.status)] += 1
        reviews = (
            await session.scalars(
                select(Run).where(
                    Run.project_id == p.id,
                    Run.kind == RunKind.REVIEW,
                    Run.status == RunStatus.SUCCEEDED,
                    Run.created_at >= week_ago,
                )
            )
        ).all()
        rejected = sum((r.result or {}).get("status") == "rejected" for r in reviews)
        overdue = await session.scalar(
            select(func.count(Milestone.id)).where(
                Milestone.project_id == p.id,
                Milestone.target_date < now.date(),
                Milestone.id.in_(
                    select(Task.milestone_id).where(
                        Task.project_id == p.id,
                        Task.status.not_in((S.DONE, S.CANCELLED)),
                    )
                ),
            )
        )
        spent_today = await usage.tokens_used_today(session, p.id)
        burnt = bool(p.daily_token_budget) and spent_today >= p.daily_token_budget
        penalty = (
            weights.get("blocked", 10) * min(count[S.BLOCKED], 3)
            + weights.get("failed", 15) * min(count[S.FAILED], 3)
            + weights.get("overdue_milestone", 10) * min(int(overdue or 0), 3)
            + weights.get("budget_burn", 20) * burnt
            + weights.get("review_rejection_rate", 15)
            * (rejected / len(reviews) if reviews else 0)
        )
        out.append(
            {
                "id": p.id,
                "name": p.name,
                "health": max(0, round(100 - penalty)),
                "done": count[S.DONE],
                "total": len(live),
                "tokens_today": spent_today,
                "standup": {
                    "finished": [
                        t.title for t in live if t.completed_at and t.completed_at >= day_ago
                    ],
                    "working": [
                        t.title
                        for t in live
                        if S(t.status) in (S.IN_PROGRESS, S.CHECKS, S.REVIEW)
                    ],
                    "blocked": [
                        f"{t.title}: {t.blocked_reason or ''}"[:200]
                        for t in live
                        if S(t.status) in (S.BLOCKED, S.FAILED)
                    ],
                    "next": [t.title for t in live if S(t.status) == S.READY][:5],
                },
            }
        )
    pending = await session.scalar(
        select(func.count(Approval.id)).where(Approval.status == ApprovalStatus.PENDING)
    )
    cost = await session.scalar(
        select(func.coalesce(func.sum(Run.cost_usd), 0)).where(
            Run.created_at >= usage.local_day_start()
        )
    )
    return {
        "projects": out,
        "pending_approvals": int(pending or 0),
        "tokens_today": await usage.tokens_used_today(session),
        "cost_today_usd": float(cost or 0),
    }
