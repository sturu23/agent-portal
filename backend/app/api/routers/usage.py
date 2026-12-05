from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.core import usage_report
from app.schemas.usage import UsageOut, UsagePoint, UsageShare, UsageWindow

router = APIRouter(prefix="/usage", tags=["usage"])


@router.get("", response_model=UsageOut)
async def get_usage(session: AsyncSession = Depends(get_session)) -> UsageOut:
    """Claude Pro usage: both windows, today's allowance, 7-day history, portal share."""
    r = await usage_report.report(session)
    return UsageOut(
        five_hour=UsageWindow(
            pct=r.five_hour_pct, resets_at=r.five_hour_resets_at,
            pause_at_pct=r.pause_at_five_hour_pct,
        ),
        seven_day=UsageWindow(
            pct=r.seven_day_pct, resets_at=r.seven_day_resets_at,
            pause_at_pct=r.pause_at_seven_day_pct,
        ),
        checked_at=r.checked_at,
        freshness_note=r.freshness_note,
        allowance_used=r.allowance.used_today,
        allowance_total=r.allowance.allowance,
        allowance_paced=r.allowance.paced,
        allowance_note=r.allowance.note,
        history=[UsagePoint(**p) for p in r.history],
        share=UsageShare(
            portal_pct=r.share.portal_pct, other_pct=r.share.other_pct,
            portal_tokens=r.share.portal_tokens, note=r.share.note,
        ),
    )  # fmt: skip
