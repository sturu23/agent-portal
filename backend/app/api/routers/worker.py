from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.config import get_settings
from app.core import control, pacing, usage
from app.core.events import commit
from app.core.settings_store import get_setting
from app.db.enums import RunStatus
from app.db.models import Agent, Run, Task

router = APIRouter(prefix="/worker", tags=["worker"])


class RunningRunOut(BaseModel):
    run_id: int
    task_id: int | None
    task_title: str | None
    agent_name: str | None
    model: str
    started_at: datetime | None


class WorkerStatusOut(BaseModel):
    paused: bool
    paused_reason: str | None
    paused_until: str | None
    max_parallel_runs: int
    running: list[RunningRunOut]
    tokens_today: int
    daily_token_cap: int
    usage: dict[str, Any] | None = Field(
        description="Latest Claude Pro usage (5-hour / 7-day %) from the CLI"
    )
    usage_limits: dict[str, Any]
    today_allowance: int = Field(description="Tokens allowed today (paced to the weekly limit)")
    allowance_paced: bool
    allowance_note: str
    weekly_resets_at: datetime | None
    api_fallback_enabled: bool
    api_cost_today_usd: float
    api_daily_usd_cap: float


class PauseIn(BaseModel):
    reason: str = Field(default="paused by user", max_length=300)
    cancel_running: bool = Field(default=False, description="Also stop runs in progress")


async def _status(session: AsyncSession) -> WorkerStatusOut:
    w = await get_setting(session, "workers")
    rows = await session.execute(
        select(Run.id, Run.task_id, Task.title, Agent.name, Run.model, Run.started_at)
        .outerjoin(Task, Task.id == Run.task_id)
        .outerjoin(Agent, Agent.id == Run.agent_id)
        .where(Run.status == RunStatus.RUNNING)
        .order_by(Run.id)
    )
    account = await usage.claude_account(session)
    today = await pacing.today(session)
    api_cfg = await get_setting(session, "api_fallback")
    return WorkerStatusOut(
        paused=bool(w.get("paused")),
        paused_reason=w.get("paused_reason"),
        paused_until=w.get("paused_until"),
        max_parallel_runs=int(w.get("max_parallel_runs") or 1),
        running=[
            RunningRunOut(
                run_id=r[0],
                task_id=r[1],
                task_title=r[2],
                agent_name=r[3],
                model=r[4],
                started_at=r[5],
            )
            for r in rows.all()
        ],
        tokens_today=today.used_today,
        daily_token_cap=today.cap,
        usage=(account.meta or {}).get("usage") if account else None,
        usage_limits=await get_setting(session, "usage_limits"),
        today_allowance=today.allowance,
        allowance_paced=today.paced,
        allowance_note=today.note,
        weekly_resets_at=today.weekly_resets_at,
        api_fallback_enabled=bool(api_cfg.get("enabled"))
        and bool(get_settings().anthropic_api_key),
        api_cost_today_usd=float(await usage.api_cost_today(session)),
        api_daily_usd_cap=float(api_cfg.get("daily_usd_cap") or 0),
    )


@router.get("", response_model=WorkerStatusOut)
async def worker_status(session: AsyncSession = Depends(get_session)) -> WorkerStatusOut:
    return await _status(session)


@router.post("/pause", response_model=WorkerStatusOut)
async def pause(body: PauseIn, session: AsyncSession = Depends(get_session)) -> WorkerStatusOut:
    """Kill switch: stop starting new runs (optionally stop the running ones too)."""
    await control.pause_workers(session, body.reason, actor="user")
    if body.cancel_running:
        run_ids = (
            await session.scalars(select(Run.id).where(Run.status == RunStatus.RUNNING))
        ).all()
        for run_id in run_ids:
            await control.request_cancel(session, run_id, then="block_task", actor="user")
    await commit(session)
    return await _status(session)


@router.post("/resume", response_model=WorkerStatusOut)
async def resume(session: AsyncSession = Depends(get_session)) -> WorkerStatusOut:
    await control.resume_workers(session, actor="user")
    await commit(session)
    return await _status(session)
