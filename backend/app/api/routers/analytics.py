from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.core import analytics
from app.schemas.analytics import EfficiencyOut, OverviewOut

router = APIRouter(prefix="/analytics", tags=["analytics"])


@router.get("/efficiency", response_model=EfficiencyOut)
async def efficiency(
    days: int = Query(default=30, ge=1, le=365), session: AsyncSession = Depends(get_session)
):
    return await analytics.efficiency(session, days)


@router.get("/overview", response_model=OverviewOut)
async def overview(session: AsyncSession = Depends(get_session)):
    return await analytics.overview(session)
