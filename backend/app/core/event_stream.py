"""Live event feed for Server-Sent Events (spec 1, 8: Activity).

Subscribe to Redis first, then replay missed events from Postgres (after Last-Event-ID),
then forward live ones. Events are de-duplicated by id, so nothing is lost or repeated
across reconnects. Postgres stays the source of truth.
"""

import asyncio
import contextlib
import json
import time
from collections import deque
from collections.abc import AsyncIterator, Callable
from typing import Any

from sqlalchemy import func, select

from app.core.events import EVENTS_CHANNEL, event_payload
from app.core.redis import new_pubsub_client
from app.db.models import Event
from app.db.session import get_sessionmaker

REPLAY_LIMIT = 500
POLL_S = 1.0


def format_sse(payload: dict[str, Any]) -> str:
    return f"id: {payload['id']}\nevent: event\ndata: {json.dumps(payload, default=str)}\n\n"


async def _replay(after_id: int) -> list[dict[str, Any]]:
    async with get_sessionmaker()() as s:
        q = select(Event).where(Event.id > after_id).order_by(Event.id).limit(REPLAY_LIMIT)
        return [event_payload(e) for e in (await s.scalars(q)).all()]


async def _latest_id() -> int:
    async with get_sessionmaker()() as s:
        return int(await s.scalar(select(func.coalesce(func.max(Event.id), 0))) or 0)


async def event_stream(
    after_id: int | None,
    *,
    heartbeat_s: float = 15.0,
    client_factory: Callable[[], Any] = new_pubsub_client,
) -> AsyncIterator[str]:
    """Yield SSE frames. `after_id=None`: only events from now on."""
    client = client_factory()
    pubsub = client.pubsub()
    await pubsub.subscribe(EVENTS_CHANNEL)
    seen: deque[int] = deque(maxlen=2000)
    try:
        start = await _latest_id() if after_id is None else after_id
        yield f"retry: 3000\nid: {start}\n\n" if after_id is None else "retry: 3000\n\n"
        for payload in await _replay(start):
            seen.append(payload["id"])
            yield format_sse(payload)

        last_beat = time.monotonic()
        while True:
            msg = await pubsub.get_message(ignore_subscribe_messages=True, timeout=POLL_S)
            if msg is None:
                if time.monotonic() - last_beat >= heartbeat_s:
                    last_beat = time.monotonic()
                    yield ": ping\n\n"
                continue
            try:
                payload = json.loads(msg["data"])
            except (TypeError, json.JSONDecodeError):
                continue
            if isinstance(payload, dict) and payload.get("live"):
                # Ephemeral (trace step): own SSE event name, no id -> Last-Event-ID unchanged.
                yield f"event: {payload['live']}\ndata: {json.dumps(payload, default=str)}\n\n"
                continue
            if payload.get("id") in seen or (payload.get("id") or 0) <= start:
                continue
            seen.append(payload["id"])
            yield format_sse(payload)
    finally:
        with contextlib.suppress(Exception):
            await pubsub.unsubscribe(EVENTS_CHANNEL)
            await pubsub.aclose()
        with contextlib.suppress(Exception):
            await client.aclose()
        await asyncio.sleep(0)
