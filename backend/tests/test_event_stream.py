import asyncio
import json

from app.core import event_stream as es
from app.core.events import commit, emit


def _data(frame: str) -> dict:
    line = next(x for x in frame.splitlines() if x.startswith("data: "))
    return json.loads(line[len("data: ") :])


async def _emit(session, type_: str) -> int:
    e = emit(session, type_, actor="test", message=type_)
    await commit(session)
    return e.id


async def test_replays_missed_events_then_streams_live(session, fake_redis, monkeypatch):
    monkeypatch.setattr(es, "POLL_S", 0.05)
    first = await _emit(session, "a.one")
    await _emit(session, "a.two")

    gen = es.event_stream(first, client_factory=lambda: fake_redis)
    assert (await anext(gen)).startswith("retry:")
    replayed = await anext(gen)
    assert _data(replayed)["type"] == "a.two"
    assert replayed.startswith(f"id: {first + 1}\n")

    live_id = await _emit(session, "a.live")
    frame = await asyncio.wait_for(anext(gen), 2)
    assert _data(frame)["id"] == live_id
    await gen.aclose()


async def test_new_client_gets_only_new_events_and_id_for_resume(session, fake_redis, monkeypatch):
    monkeypatch.setattr(es, "POLL_S", 0.05)
    old = await _emit(session, "old")
    gen = es.event_stream(None, client_factory=lambda: fake_redis)
    hello = await anext(gen)
    assert f"id: {old}" in hello  # EventSource resumes from here after a reconnect
    new = await _emit(session, "new")
    assert _data(await asyncio.wait_for(anext(gen), 2))["id"] == new
    await gen.aclose()


async def test_duplicates_are_dropped_and_heartbeat_sent(session, fake_redis, monkeypatch):
    monkeypatch.setattr(es, "POLL_S", 0.02)
    gen = es.event_stream(0, client_factory=lambda: fake_redis, heartbeat_s=0.05)
    await anext(gen)  # retry
    eid = await _emit(session, "x")
    assert _data(await asyncio.wait_for(anext(gen), 2))["id"] == eid  # from replay or live
    # the same event arriving again (replay + pub/sub overlap) is not repeated
    await fake_redis.publish("portal:events", json.dumps({"id": eid, "type": "x"}))
    assert await asyncio.wait_for(anext(gen), 2) == ": ping\n\n"
    await gen.aclose()
    assert fake_redis._subs[-1].closed


def test_stream_route_is_registered():
    from app.api.main import app

    assert "/api/events/stream" in app.openapi()["paths"]
