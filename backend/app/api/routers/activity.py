from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.core import activity
from app.schemas.activity import ActivityOverview

router = APIRouter(prefix="/activity", tags=["activity"])


@router.get("/overview", response_model=ActivityOverview)
async def overview(session: AsyncSession = Depends(get_session)) -> ActivityOverview:
    """Agents (status, current run, live steps, last runs) and the task pipeline, in one call.

    The page stays current through the SSE feed: events, plus `event: step` frames
    (see LiveStepFrame) for every trace step of a running run.
    """
    return ActivityOverview.model_validate(await activity.overview(session))
