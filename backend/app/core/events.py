"""Event log: every state change is recorded here (activity feed, audit, analytics).

Usage:
    emit(session, "project.created", actor="user", message=..., project_id=p.id)
    await commit(session)   # commits, then publishes to Redis

Events are written in the same transaction as the change they describe. Publishing to
Redis happens after commit and is best-effort: the DB is the source of truth, and SSE
clients replay missed events from the DB (Phase 2).
"""

import json
import logging
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.db.models import Event

log = logging.getLogger(__name__)

EVENTS_CHANNEL = "portal:events"
_PENDING = "pending_events"


def emit(
    session: AsyncSession,
    type: str,
    *,
    actor: str = "system",
    message: str = "",
    project_id: int | None = None,
    task_id: int | None = None,
    run_id: int | None = None,
    data: dict[str, Any] | None = None,
) -> Event:
    event = Event(
        type=type,
        actor=actor,
        message=message,
        project_id=project_id,
        task_id=task_id,
        run_id=run_id,
        data=data or {},
    )
    session.add(event)
    session.info.setdefault(_PENDING, []).append(event)
    return event


def event_payload(e: Event) -> dict[str, Any]:
    return {
        "id": e.id,
        "ts": e.ts.isoformat() if e.ts else None,
        "type": e.type,
        "actor": e.actor,
        "message": e.message,
        "project_id": e.project_id,
        "task_id": e.task_id,
        "run_id": e.run_id,
        "data": e.data,
    }


async def publish(events: list[Event]) -> None:
    if not events:
        return
    try:
        redis = get_redis()
        for e in events:
            await redis.publish(EVENTS_CHANNEL, json.dumps(event_payload(e), default=str))
    except Exception as exc:  # noqa: BLE001 — Redis down must not break writes
        log.warning("event publish failed (%s); clients will replay from DB", exc)


async def publish_live(payload: dict[str, Any]) -> None:
    """Ephemeral message on the live feed (e.g. a trace step): not stored, no event id."""
    try:
        await get_redis().publish(EVENTS_CHANNEL, json.dumps(payload, default=str))
    except Exception as exc:  # noqa: BLE001 — best effort
        log.debug("live publish failed: %s", exc)


async def commit(session: AsyncSession) -> None:
    """Commit the session, then publish events emitted in it."""
    pending: list[Event] = session.info.pop(_PENDING, [])
    try:
        await session.commit()
    except Exception:
        session.info[_PENDING] = []
        raise
    for e in pending:
        await session.refresh(e)
    await publish(pending)
