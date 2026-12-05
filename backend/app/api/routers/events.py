from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.core.event_stream import event_stream
from app.db.models import Event
from app.schemas.activity import LiveStepFrame

router = APIRouter(prefix="/events", tags=["events"])


class EventOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    ts: datetime
    type: str
    actor: str
    message: str
    project_id: int | None
    task_id: int | None
    run_id: int | None
    data: dict[str, Any]


@router.get(
    "/stream",
    response_class=StreamingResponse,
    responses={
        200: {
            "model": LiveStepFrame,
            "content": {"text/event-stream": {}},
            "description": "`event: event` frames carry an EventOut; `event: step` frames "
            "(no id) carry a LiveStepFrame for each trace step of a running run.",
        }
    },
)
async def stream_events(
    after_id: int | None = Query(default=None, description="Replay events after this id"),
    last_event_id: str | None = Header(default=None),
) -> StreamingResponse:
    """Live activity feed (Server-Sent Events). Reconnects resume from Last-Event-ID."""
    start = after_id
    if last_event_id and last_event_id.isdigit():
        start = int(last_event_id)
    return StreamingResponse(
        event_stream(start),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("", response_model=list[EventOut])
async def list_events(
    project_id: int | None = None,
    task_id: int | None = None,
    type_prefix: str | None = Query(default=None, max_length=64),
    before_id: int | None = None,
    after_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> list[Event]:
    """Newest first. `after_id` fetches events newer than a known id (replay)."""
    q = select(Event)
    if project_id is not None:
        q = q.where(Event.project_id == project_id)
    if task_id is not None:
        q = q.where(Event.task_id == task_id)
    if type_prefix:
        q = q.where(Event.type.startswith(type_prefix))
    if before_id is not None:
        q = q.where(Event.id < before_id)
    if after_id is not None:
        q = q.where(Event.id > after_id)
    q = q.order_by(Event.id.desc()).limit(limit)
    return list((await session.scalars(q)).all())
