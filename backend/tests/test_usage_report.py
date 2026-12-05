"""Claude Pro usage report: windows, freshness, history and the portal / other split."""

from datetime import UTC, datetime, timedelta

from sqlalchemy import select

from app.core import usage, usage_report
from app.core.providers.base import RateLimit
from app.core.usage_report import _Run, estimate_share
from app.db.enums import RunKind, RunStatus
from app.db.models import Account, Run, UsageSnapshot

T0 = datetime(2026, 12, 1, 8, 0, tzinfo=UTC)


def at(minutes: float) -> datetime:
    return T0 + timedelta(minutes=minutes)


def test_busy_intervals_give_the_rate_and_idle_rises_count_as_other_use():
    runs = [
        _Run(at(0), at(30), 100_000),  # 0-30: busy, +2% -> 2% per 100k tokens
        _Run(at(30), at(60), 100_000),  # 30-60: busy, +2%
        _Run(at(60), at(65), 50_000),  # 60-300: mostly idle (my own use): +5%, not a rate sample
    ]
    points = [(at(0), 10.0), (at(30), 12.0), (at(60), 14.0), (at(300), 19.0)]
    share = estimate_share(19.0, points, runs, at(300))
    assert share.portal_tokens == 250_000
    assert share.portal_pct == 5.0 and share.other_pct == 14.0
    assert "estimate" in share.note


def test_no_portal_runs_means_all_other_use_and_no_history_means_no_estimate():
    assert estimate_share(7.0, [(at(0), 7.0)], [], at(10)).other_pct == 7.0
    share = estimate_share(7.0, [(at(0), 7.0)], [_Run(at(0), at(5), 1000)], at(10))
    assert share.portal_pct is None and "not enough" in share.note


def test_portal_share_never_exceeds_the_total():
    runs = [_Run(at(0), at(30), 10_000), _Run(at(31), at(60), 1_000_000)]
    share = estimate_share(5.0, [(at(0), 0.0), (at(30), 5.0)], runs, at(60))
    assert share.portal_pct == 5.0 and share.other_pct == 0.0


async def test_usage_endpoint_shows_windows_thresholds_history_and_freshness(client, session):
    now = datetime.now(UTC)
    reset = now + timedelta(days=3)
    run = Run(
        kind=RunKind.DEV,
        provider="claude_code",
        model="claude-sonnet-5-5",
        status=RunStatus.SUCCEEDED,
        started_at=now - timedelta(minutes=12),
        input_tokens=500,
    )
    session.add(run)
    await session.flush()
    rl = RateLimit(
        status="allowed",
        five_hour_pct=64,
        five_hour_resets_at=now + timedelta(hours=2),
        seven_day_pct=31,
        seven_day_resets_at=reset,
    )
    await usage.record_rate_limit(session, rl, run)
    await session.commit()

    out = (await client.get("/api/usage")).json()
    assert out["five_hour"]["pct"] == 64 and out["five_hour"]["pause_at_pct"] == 90
    assert out["seven_day"]["pct"] == 31 and out["seven_day"]["pause_at_pct"] == 85
    # the CLI reports usage when a run starts: that is how fresh the value is
    assert datetime.fromisoformat(out["checked_at"]) == run.started_at
    assert "no token-free" in out["freshness_note"]
    assert [p["seven_day_pct"] for p in out["history"]] == [31]
    assert out["share"]["portal_tokens"] == 500 and out["allowance_total"] > 0


async def test_an_older_report_does_not_replace_a_newer_one(session):
    now = datetime.now(UTC)
    new = Run(kind=RunKind.DEV, provider="claude_code", model="m", started_at=now)
    old = Run(kind=RunKind.DEV, provider="claude_code", model="m", started_at=now - timedelta(1))
    session.add_all([new, old])
    await session.flush()
    await usage.record_rate_limit(session, RateLimit(status="allowed", seven_day_pct=40), new)
    await usage.record_rate_limit(session, RateLimit(status="allowed", seven_day_pct=30), old)
    await session.commit()
    account = await session.scalar(select(Account).where(Account.provider == "claude_code"))
    assert account.meta["usage"]["seven_day_pct"] == 40
    assert len((await session.scalars(select(UsageSnapshot))).all()) == 2
    report = await usage_report.report(session)
    assert report.seven_day_pct == 40
