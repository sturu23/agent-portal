"""Pacing (autonomy 4): daily allowance from the weekly usage, API fallback."""

import asyncio
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import control, pacing, usage
from app.core.events import commit
from app.core.providers.base import Outcome, RateLimit, RunResult
from app.core.providers.claude_code import ClaudeCodeProvider
from app.core.settings_store import get_setting, set_setting
from app.db.enums import RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Run, Task
from app.db.session import get_sessionmaker
from app.worker.engine import Worker
from tests.fakes import FakeProvider

CFG = {"enabled": True, "night_start_hour": 22, "night_end_hour": 7, "night_weight": 2}


def local(y, m, d, h=0) -> datetime:
    return datetime(y, m, d, h).astimezone()  # naive -> local time zone


# --- pure functions ---------------------------------------------------------------------------


def test_night_hours_count_double():
    day = pacing.weighted_hours(local(2026, 12, 7, 0), local(2026, 12, 8, 0), CFG)
    assert day == 9 * 2 + 15  # 22-07 = 9 night hours
    assert pacing.weighted_hours(local(2026, 12, 7, 12), local(2026, 12, 7, 13), CFG) == 1
    assert pacing.weighted_hours(local(2026, 12, 7, 23), local(2026, 12, 8, 1), CFG) == 4
    assert pacing.is_night(3, CFG) and not pacing.is_night(7, CFG)
    assert pacing.is_night(1, {"night_start_hour": 0, "night_end_hour": 6})


def _compute(**kw):
    base = dict(
        now=local(2026, 12, 7, 0),
        cap=10_000_000,
        used_today=0,
        window_tokens=1_000_000,
        weekly_pct=10.0,
        resets_at=local(2026, 12, 11, 0),  # 4 full days left
        target_pct=85.0,
        cfg=CFG,
    )
    return pacing.compute(**{**base, **kw})


def test_allowance_spreads_the_rest_of_the_week_over_the_days_left():
    a = _compute()
    # 100k tokens per 1%, 75% left = 7.5M over 4 equal days
    assert a.paced and a.allowance == 7_500_000 // 4
    assert a.until == local(2026, 12, 8, 0)
    assert "7,500,000 tokens left" in a.note and "4.0 days" in a.note


def test_allowance_is_capped_by_the_daily_limit():
    a = _compute(cap=1_000_000)
    assert a.allowance == 1_000_000 and "capped by the daily limit" in a.note


def test_used_tokens_today_count_into_the_days_share():
    # Midday: 600k used today; the day's share is computed from the start of the day.
    a = _compute(now=local(2026, 12, 7, 12), used_today=600_000)
    assert a.allowance == (7_500_000 + 600_000) // 4
    assert not a.reached


def test_last_day_gets_everything_up_to_the_reset():
    a = _compute(now=local(2026, 12, 10, 9), resets_at=local(2026, 12, 10, 18))
    assert a.allowance == 7_500_000 and a.until == local(2026, 12, 10, 18)


@pytest.mark.parametrize(
    ("kw", "note"),
    [
        ({"weekly_pct": None}, "no current weekly usage"),
        ({"resets_at": local(2026, 12, 6)}, "no current weekly usage"),  # stale
        ({"weekly_pct": 1.0}, "too low to estimate"),
        ({"window_tokens": 0}, "too low to estimate"),
        ({"target_pct": None}, "no weekly pause threshold"),
        ({"cfg": {**CFG, "enabled": False}}, "pacing is off"),
    ],
)
def test_without_usable_data_the_daily_cap_applies(kw, note):
    a = _compute(cap=500_000, **kw)
    assert not a.paced and a.allowance == 500_000 and note in a.note


def test_weekly_threshold_reached_is_left_to_the_usage_pause():
    a = _compute(weekly_pct=90.0, used_today=42, cap=500)
    assert not a.paced and a.allowance == 500 and "usage pause applies" in a.note


def test_usage_pause_reasons():
    assert usage.is_usage_pause("Claude 7-day usage 86% ≥ 85%")
    assert usage.is_usage_pause("Claude usage limit reached")
    assert not usage.is_usage_pause("Claude Code CLI not found (set CLAUDE_BIN)")
    assert not usage.is_usage_pause("daily token cap reached (1/1)")
    assert not usage.is_usage_pause(None)


# --- worker -------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def worktree_root(monkeypatch, tmp_path) -> Path:
    root = tmp_path / "worktrees"
    monkeypatch.setattr(get_settings(), "worktree_root", str(root))
    return root


@pytest.fixture
async def task_id(client, session, git_repo: Path) -> int:
    pid = (
        await client.post("/api/projects", json={"name": "P", "repo_path": str(git_repo)})
    ).json()["id"]
    dev = await session.scalar(select(Agent.id).where(Agent.key == "backend_dev"))
    body = {"project_id": pid, "title": "Add hello", "assigned_agent_id": dev, "run": True}
    r = await client.post("/api/tasks", json={**body, "complexity": 3, "risk": "medium"})
    return r.json()["id"]


async def _usage(session, pct: float, resets_at: datetime, tokens: int) -> None:
    account = await usage.claude_account(session)
    account.meta = {"usage": {"seven_day_pct": pct, "seven_day_resets_at": resets_at.isoformat()}}
    session.add(
        Run(
            kind=RunKind.DEV,
            provider="claude_code",
            model="m",
            status=RunStatus.SUCCEEDED,
            input_tokens=tokens,
        )
    )
    await session.commit()


async def test_worker_pauses_when_todays_allowance_is_used(client, session, task_id):
    # 200k tokens = 20% this week, 65% left to the 85% threshold = 650k over ~6 days: about
    # 120k/day (below the 500k cap), and 200k are already used today.
    await _usage(session, 20.0, datetime.now(UTC) + timedelta(days=6), 200_000)
    p = FakeProvider()
    w = Worker(lambda: p, get_sessionmaker())
    await asyncio.gather(*await w.tick())
    assert p.requests == []
    st = await get_setting(session, "workers")
    assert st["paused"] and "today's allowance reached (200,000/" in st["paused_reason"]
    assert datetime.fromisoformat(st["paused_until"]) == usage.next_local_midnight()

    status = (await client.get("/api/worker")).json()
    assert status["allowance_paced"] and 0 < status["today_allowance"] < 200_000
    assert "tokens left until 85%" in status["allowance_note"]
    assert status["weekly_resets_at"] and status["api_fallback_enabled"] is False


async def test_api_fallback_runs_only_during_a_usage_pause_within_its_cap(
    client, session, task_id, monkeypatch
):
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "sk-test")
    await set_setting(session, "api_fallback", {"enabled": True, "daily_usd_cap": 1.0})
    reset = datetime.now(UTC) + timedelta(hours=3)
    await control.auto_pause(session, "Claude 7-day usage 86% ≥ 85%", until=reset)
    await commit(session)

    pro, api = FakeProvider(), FakeProvider(cost_is_equivalent=False)
    w = Worker(lambda: pro, get_sessionmaker(), api_provider_factory=lambda: api)
    await asyncio.gather(*await w.tick())
    assert pro.requests == [] and len(api.requests) == 1
    session.expire_all()
    assert (await session.get(Task, task_id)).status == TaskStatus.CHECKS
    run = await session.scalar(select(Run).where(Run.task_id == task_id, Run.kind == "dev"))
    assert run.provider == "api" and run.cost_is_equivalent is False
    assert await usage.api_cost_today(session) == Decimal("0.0012")
    assert (await get_setting(session, "workers"))["paused"]  # still paused for Pro

    # cap reached: nothing more runs
    run.cost_usd = Decimal("1.5")
    await session.commit()
    assert not await w._api_fallback(session)

    # a manual pause never falls back to the API
    run.cost_usd = Decimal(0)
    await control.pause_workers(session, "Claude usage pause by hand")
    await commit(session)
    assert not await w._api_fallback(session)


async def test_api_fallback_is_off_by_default(client, session, task_id, monkeypatch):
    monkeypatch.setattr(get_settings(), "anthropic_api_key", "sk-test")
    await control.auto_pause(
        session, "Claude usage limit reached", until=datetime.now(UTC) + timedelta(hours=1)
    )
    await commit(session)
    api = FakeProvider()
    w = Worker(lambda: FakeProvider(), get_sessionmaker(), api_provider_factory=lambda: api)
    assert await w.tick() == [] and api.requests == []


async def test_api_provider_marks_real_cost_and_drops_usage_windows(monkeypatch):
    p = ClaudeCodeProvider(["x"], api_key="sk-test")
    assert p.kind == "api" and ClaudeCodeProvider(["x"]).kind == "claude_code"

    async def fake_run(req, on_step, should_cancel):
        return RunResult(outcome=Outcome.SUCCEEDED, rate_limit=RateLimit(status="allowed"))

    monkeypatch.setattr(p, "_run", fake_run)
    result = await p.run(None, None, None)
    assert result.cost_is_equivalent is False and result.rate_limit is None


async def test_pacing_settings_are_validated(client):
    r = await client.put("/api/settings/pacing", json={"night_start_hour": 30})
    assert r.status_code == 422 and "pacing.night_start_hour" in r.text
    r = await client.put("/api/settings/api_fallback", json={"daily_usd_cap": -1})
    assert r.status_code == 422
    r = await client.put("/api/settings/api_fallback", json={"enabled": True, "daily_usd_cap": 3})
    assert r.status_code == 200
