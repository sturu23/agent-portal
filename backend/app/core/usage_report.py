"""Claude Pro usage for the sidebar and Overview: both windows, history, portal share.

Freshness: the Claude Code CLI reports usage only inside a run that spends tokens (a
`rate_limit_event` at the run's start); its docs list no token-free usage check (no
`claude usage` command, `/usage` is interactive-only, the statusline's `rate_limits` only
exist after an API response). So this always shows the last value a portal run reported.

Portal vs. everything else (an estimate): the CLI gives one percentage for all use of the
subscription. Between two consecutive snapshots the percentage rises by Δ. Where portal
runs kept the account busy (at most `BUSY_IDLE` without a portal run in between), Δ is
taken as portal use; Σ Δ / Σ tokens there gives % per portal token. The portal's share of
the week = that rate × the portal's tokens in the window (at most the total); the rest is
my own Claude Code / claude.ai use. Without such intervals there is no estimate.
"""

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import pacing, usage
from app.core.settings_store import get_setting
from app.db.enums import ProviderKind
from app.db.models import Run, UsageSnapshot

WEEK = timedelta(days=7)
BUSY_IDLE = timedelta(minutes=10)
SAME_WINDOW = timedelta(hours=1)  # resets_at values within this are the same window
MAX_POINTS = 400
FRESHNESS_NOTE = (
    "Claude Code reports usage only while an agent run spends tokens; it has no token-free "
    "usage check, so this is the last known value."
)


@dataclass
class Share:
    portal_pct: float | None = None
    other_pct: float | None = None
    portal_tokens: int = 0
    note: str = ""


@dataclass
class _Run:
    start: datetime
    end: datetime
    tokens: int


def _busy(runs: list[_Run], a: datetime, b: datetime) -> timedelta:
    """Time in [a, b) covered by at least one run."""
    spans = sorted((max(r.start, a), min(r.end, b)) for r in runs if r.end > a and r.start < b)
    total, cur_s, cur_e = timedelta(0), None, None
    for s, e in spans:
        if cur_e is None or s > cur_e:
            if cur_e is not None:
                total += cur_e - cur_s
            cur_s, cur_e = s, e
        else:
            cur_e = max(cur_e, e)
    if cur_e is not None:
        total += cur_e - cur_s
    return total


def estimate_share(
    pct: float, points: list[tuple[datetime, float]], runs: list[_Run], now: datetime
) -> Share:
    """`points`: (time, 7-day %) of the current window, oldest first; `runs`: portal runs."""
    tokens = sum(r.tokens for r in runs)
    share = Share(portal_tokens=tokens)
    if tokens == 0:
        share.portal_pct, share.other_pct = 0.0, pct
        share.note = "no portal runs in this window: all of it is other use"
        return share
    rise = used = 0.0
    for (ta, pa), (tb, pb) in zip(points, points[1:], strict=False):
        inside = [r for r in runs if ta <= r.start < tb]
        if pb < pa or not inside:
            continue
        if (tb - ta) - _busy(runs, ta, tb) <= BUSY_IDLE:
            rise += pb - pa
            used += sum(r.tokens for r in inside)
    if rise <= 0 or used <= 0:
        share.note = "not enough usage history yet to tell portal use from other use"
        return share
    portal = min(pct, rise / used * tokens)
    share.portal_pct, share.other_pct = round(portal, 1), round(pct - portal, 1)
    share.note = "estimate from the usage rises while portal agents were working"
    return share


def _dt(v: Any) -> datetime | None:
    return datetime.fromisoformat(v) if v else None


@dataclass
class Report:
    five_hour_pct: float | None
    five_hour_resets_at: datetime | None
    seven_day_pct: float | None
    seven_day_resets_at: datetime | None
    checked_at: datetime | None
    pause_at_five_hour_pct: float | None
    pause_at_seven_day_pct: float | None
    allowance: pacing.Allowance
    history: list[dict[str, Any]] = field(default_factory=list)
    share: Share = field(default_factory=Share)
    freshness_note: str = FRESHNESS_NOTE


async def report(session: AsyncSession, now: datetime | None = None) -> Report:
    now = now or datetime.now(UTC)
    account = await usage.claude_account(session)
    u = ((account.meta or {}).get("usage") or {}) if account else {}
    limits = await get_setting(session, "usage_limits")
    out = Report(
        five_hour_pct=u.get("five_hour_pct"),
        five_hour_resets_at=_dt(u.get("five_hour_resets_at")),
        seven_day_pct=u.get("seven_day_pct"),
        seven_day_resets_at=_dt(u.get("seven_day_resets_at")),
        checked_at=_dt(u.get("checked_at")),
        pause_at_five_hour_pct=limits.get("pause_at_five_hour_pct"),
        pause_at_seven_day_pct=limits.get("pause_at_seven_day_pct"),
        allowance=await pacing.today(session, now),
    )
    snaps = (
        await session.scalars(
            select(UsageSnapshot)
            .where(UsageSnapshot.taken_at >= now - WEEK)
            .order_by(UsageSnapshot.taken_at)
        )
    ).all()
    step = max(1, len(snaps) // MAX_POINTS)
    keep = [s for i, s in enumerate(snaps) if i % step == 0 or i == len(snaps) - 1]
    out.history = [
        {"at": s.taken_at, "seven_day_pct": s.seven_day_pct, "five_hour_pct": s.five_hour_pct}
        for s in keep
    ]

    resets = out.seven_day_resets_at
    if out.seven_day_pct is None or resets is None or resets <= now:
        out.share.note = "no current weekly usage yet"
        return out
    start = resets - WEEK
    points = [
        (s.taken_at, float(s.seven_day_pct))
        for s in snaps
        if s.seven_day_pct is not None
        and s.taken_at >= start
        and s.seven_day_resets_at is not None
        and abs(s.seven_day_resets_at - resets) <= SAME_WINDOW
    ]
    rows = (
        await session.execute(
            select(Run.started_at, Run.finished_at, Run.created_at, usage.RUN_TOKENS).where(
                Run.created_at >= start, Run.provider != ProviderKind.API
            )
        )
    ).all()
    runs = [_Run(st or cr, fin or now, int(tok or 0)) for st, fin, cr, tok in rows if (st or cr)]
    out.share = estimate_share(float(out.seven_day_pct), points, runs, now)
    return out
