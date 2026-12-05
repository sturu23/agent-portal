"""Pacing (autonomy 4): today's token allowance follows the weekly Claude Pro limit.

The CLI reports the 7-day usage as a percentage. Tokens the portal used in the same window
divided by that percentage give tokens per 1%; the tokens left up to the weekly pause
threshold (`usage_limits.pause_at_seven_day_pct`) are spread over the hours until the
reset, with night hours weighted higher (the worker should do most work while I sleep).
Today's share is today's allowance; the fixed daily cap (`budgets.daily_token_budget`)
stays an upper safety limit. Without usage data (or below `min_weekly_pct`) the cap is the
allowance. Pure functions + one async loader; the worker pauses when the allowance is used.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import usage
from app.core.settings_store import effective_budgets, get_setting
from app.db.enums import ProviderKind
from app.db.models import Run

WEEK = timedelta(days=7)


@dataclass
class Allowance:
    allowance: int  # tokens allowed today (all runs), never above `cap`
    cap: int  # the fixed daily safety cap
    used_today: int
    paced: bool  # True: derived from the weekly usage; False: the cap applies
    note: str
    weekly_pct: float | None = None
    weekly_resets_at: datetime | None = None
    target_pct: float | None = None  # the weekly pause threshold the pacing aims for
    until: datetime | None = None  # when the allowance renews (local midnight or the reset)

    @property
    def reached(self) -> bool:
        return self.used_today >= self.allowance


def is_night(hour: int, cfg: dict[str, Any]) -> bool:
    start, end = int(cfg.get("night_start_hour", 22)), int(cfg.get("night_end_hour", 7))
    if start == end:
        return False
    return hour >= start or hour < end if start > end else start <= hour < end


def weighted_hours(start: datetime, end: datetime, cfg: dict[str, Any]) -> float:
    """Hours between start and end (local clock), night hours counted `night_weight` times."""
    weight = float(cfg.get("night_weight", 2))
    total, t = 0.0, start.astimezone()
    end = end.astimezone()
    while t < end:
        nxt = min(end, t.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
        total += (nxt - t).total_seconds() / 3600 * (weight if is_night(t.hour, cfg) else 1.0)
        t = nxt
    return total


def compute(
    *,
    now: datetime,
    cap: int,
    used_today: int,
    window_tokens: int,
    weekly_pct: float | None,
    resets_at: datetime | None,
    target_pct: float | None,
    cfg: dict[str, Any],
) -> Allowance:
    midnight = usage.next_local_midnight(now)
    base = Allowance(
        allowance=cap,
        cap=cap,
        used_today=used_today,
        paced=False,
        note="",
        weekly_pct=weekly_pct,
        weekly_resets_at=resets_at,
        target_pct=target_pct,
        until=midnight,
    )
    if not cfg.get("enabled", True):
        base.note = "pacing is off: the daily cap applies"
        return base
    if weekly_pct is None or resets_at is None or resets_at <= now:
        base.note = "no current weekly usage yet: the daily cap applies"
        return base
    if target_pct is None:
        base.note = "no weekly pause threshold set: the daily cap applies"
        return base
    if weekly_pct >= target_pct:
        # The usage pause (`usage.usage_pause`) handles this; a manual resume still works.
        base.note = f"weekly usage {weekly_pct:g}% ≥ {target_pct:g}%: the usage pause applies"
        return base
    if weekly_pct < float(cfg.get("min_weekly_pct", 2)) or window_tokens <= 0:
        base.note = f"weekly usage {weekly_pct:g}% is too low to estimate: the daily cap applies"
        return base

    per_pct = window_tokens / weekly_pct
    remaining = (target_pct - weekly_pct) * per_pct
    day_start = max(usage.local_day_start(now), resets_at - WEEK)
    day_end = min(midnight, resets_at)
    total = weighted_hours(day_start, resets_at, cfg)
    share = weighted_hours(day_start, day_end, cfg) / total if total > 0 else 1.0
    paced = int((remaining + used_today) * share)
    days = (resets_at - now).total_seconds() / 86400
    base.allowance, base.paced, base.until = min(cap, paced), True, day_end
    base.note = (
        f"{int(remaining):,} tokens left until {target_pct:g}% of the weekly limit "
        f"(≈{int(per_pct):,} per 1%), {days:.1f} days to the reset"
        + ("; capped by the daily limit" if paced > cap else "")
    )
    return base


async def window_tokens(session: AsyncSession, since: datetime) -> int:
    """Subscription tokens (not API fallback runs) since `since`."""
    q = select(func.coalesce(func.sum(usage.RUN_TOKENS), 0)).where(
        Run.created_at >= since, Run.provider != ProviderKind.API
    )
    return int(await session.scalar(q) or 0)


async def today(session: AsyncSession, now: datetime | None = None) -> Allowance:
    now = now or datetime.now(UTC)
    cap = (await effective_budgets(session))["daily_token_budget"]
    used = await usage.tokens_used_today(session)
    account = await usage.claude_account(session)
    u = ((account.meta or {}).get("usage") or {}) if account else {}
    pct = u.get("seven_day_pct")
    resets = (
        datetime.fromisoformat(u["seven_day_resets_at"]) if u.get("seven_day_resets_at") else None
    )
    target = (await get_setting(session, "usage_limits")).get("pause_at_seven_day_pct")
    cfg = await get_setting(session, "pacing")
    tokens = await window_tokens(session, resets - WEEK) if resets is not None else 0
    return compute(
        now=now,
        cap=cap,
        used_today=used,
        window_tokens=tokens,
        weekly_pct=float(pct) if pct is not None else None,
        resets_at=resets,
        target_pct=float(target) if target is not None else None,
        cfg=cfg,
    )
