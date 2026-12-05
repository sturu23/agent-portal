"""Token budgets and subscription usage (spec 4, 9.9).

- Daily token cap: all tokens of all runs since local midnight (input incl. cache + output).
- Claude Pro usage: the CLI reports 5-hour / 7-day utilization on every run; the worker
  pauses when it reaches the `usage_limits` thresholds and resumes after the reset.
"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.providers.base import CACHE_READ_DIVISOR, RateLimit
from app.db.enums import AccountStatus, ProviderKind, RunKind, RunStatus
from app.db.models import Account, Run, Task, UsageSnapshot

RUN_TOKENS = Run.input_tokens + Run.output_tokens + Run.cache_read_tokens + Run.cache_write_tokens
BUDGET_REASON = "token budget reached"
DEFAULT_BUDGET_COMPLEXITY = 3


def task_budget(task: Task, pipe: dict[str, Any]) -> int | None:
    """Tokens the task may use: its raised budget, else the table by complexity (None = off)."""
    if task.token_budget:
        return int(task.token_budget)
    table = pipe.get("task_token_budget") or {}
    value = table.get(str(task.complexity or DEFAULT_BUDGET_COMPLEXITY))
    return int(value) if value else None


# Effective tokens (task budgets): cache reads at 10%, like their price.
RUN_EFFECTIVE_TOKENS = (
    Run.input_tokens + Run.output_tokens + Run.cache_write_tokens
    + Run.cache_read_tokens / CACHE_READ_DIVISOR
)  # fmt: skip


async def task_tokens_spent(session: AsyncSession, task_id: int) -> int:
    """Effective tokens of all the task's runs (developer, review, triage)."""
    q = select(func.coalesce(func.sum(RUN_EFFECTIVE_TOKENS), 0)).where(Run.task_id == task_id)
    return int(await session.scalar(q) or 0)


def budget_reason(spent: int, budget: int) -> str:
    return f"{BUDGET_REASON}: {spent / 1000:.0f}k of {budget / 1000:.0f}k effective tokens"


def local_day_start(now: datetime | None = None) -> datetime:
    local = (now or datetime.now(UTC)).astimezone()
    return local.replace(hour=0, minute=0, second=0, microsecond=0)


def next_local_midnight(now: datetime | None = None) -> datetime:
    return local_day_start(now) + timedelta(days=1)


async def tokens_used_today(
    session: AsyncSession, project_id: int | None = None, model: str | None = None
) -> int:
    q = select(func.coalesce(func.sum(RUN_TOKENS), 0)).where(Run.created_at >= local_day_start())
    if project_id is not None:
        q = q.where(Run.project_id == project_id)
    if model is not None:
        q = q.where(Run.model == model)
    return int(await session.scalar(q) or 0)


async def recent_run_tokens(
    session: AsyncSession, complexity: int | None, limit: int = 20
) -> list[int]:
    """Tokens of recent successful developer runs on tasks of this complexity (estimates)."""
    if complexity is None:
        return []
    q = (
        select(RUN_TOKENS)
        .join(Task, Task.id == Run.task_id)
        .where(
            Run.kind == RunKind.DEV,
            Run.status == RunStatus.SUCCEEDED,
            Task.complexity == complexity,
        )
        .order_by(Run.id.desc())
        .limit(limit)
    )
    return [int(t) for t in (await session.scalars(q)).all()]


async def task_cost_spent(session: AsyncSession, task_id: int) -> Decimal:
    q = select(func.coalesce(func.sum(Run.cost_usd), 0)).where(Run.task_id == task_id)
    return Decimal(await session.scalar(q) or 0)


async def claude_account(session: AsyncSession) -> Account | None:
    return await session.scalar(
        select(Account).where(Account.provider == ProviderKind.CLAUDE_CODE).order_by(Account.id)
    )


def _iso(d: datetime | None) -> str | None:
    return d.isoformat() if d else None


async def record_rate_limit(session: AsyncSession, rl: RateLimit, run: Run | None = None) -> None:
    """Store the latest usage on the Claude Code account (sidebar, Overview, pacing) and keep
    it as history (`usage_snapshots`). The CLI reports it once per run, at the run's start,
    so the value is from when the run started (Claude Code has no token-free usage check)."""
    observed = (run.started_at if run is not None else None) or datetime.now(UTC)
    session.add(
        UsageSnapshot(
            taken_at=observed,
            source="run",
            run_id=run.id if run is not None else None,
            five_hour_pct=rl.five_hour_pct,
            five_hour_resets_at=rl.five_hour_resets_at,
            seven_day_pct=rl.seven_day_pct,
            seven_day_resets_at=rl.seven_day_resets_at,
        )
    )
    account = await claude_account(session)
    if account is None:
        return
    previous = ((account.meta or {}).get("usage") or {}).get("checked_at")
    # Runs finish out of order: never replace a value observed later.
    if previous is None or datetime.fromisoformat(previous) <= observed:
        account.meta = {
            **(account.meta or {}),
            "usage": {
                "status": rl.status,
                "five_hour_pct": rl.five_hour_pct,
                "five_hour_resets_at": _iso(rl.five_hour_resets_at),
                "seven_day_pct": rl.seven_day_pct,
                "seven_day_resets_at": _iso(rl.seven_day_resets_at),
                "checked_at": observed.isoformat(),
            },
        }
    if rl.status == "rejected":
        account.status = AccountStatus.LIMITED
        account.limit_reset_at = rl.resets_at or datetime.now(UTC) + timedelta(hours=1)


def usage_pause(rl: RateLimit, limits: dict[str, Any]) -> tuple[str, datetime] | None:
    """(reason, resume_at) if usage is at or above a threshold, else None."""
    checks = [
        ("7-day", rl.seven_day_pct, limits.get("pause_at_seven_day_pct"), rl.seven_day_resets_at),
        ("5-hour", rl.five_hour_pct, limits.get("pause_at_five_hour_pct"), rl.five_hour_resets_at),
    ]
    for name, pct, threshold, resets_at in checks:
        if pct is not None and threshold is not None and pct >= float(threshold):
            until = resets_at or datetime.now(UTC) + timedelta(hours=1)
            return f"Claude {name} usage {pct:g}% ≥ {threshold}%", until
    return None


def is_usage_pause(reason: str | None) -> bool:
    """A pause caused by the Claude Pro usage limits (see `usage_pause` and the runners)."""
    return bool(reason) and reason.startswith("Claude ") and "usage" in reason


async def api_cost_today(session: AsyncSession) -> Decimal:
    """USD spent today by API-fallback runs (billed to ANTHROPIC_API_KEY)."""
    q = select(func.coalesce(func.sum(Run.cost_usd), 0)).where(
        Run.created_at >= local_day_start(), Run.provider == ProviderKind.API
    )
    return Decimal(await session.scalar(q) or 0)
