import json

from app.core.events import EVENTS_CHANNEL, commit, emit


async def test_settings_roundtrip(client):
    s = (await client.get("/api/settings")).json()
    assert s["pipeline"]["max_review_rounds"] == 2
    assert s["workers"]["max_parallel_runs"] == 1

    new = {**s["pipeline"], "max_review_rounds": 3}
    r = await client.put("/api/settings/pipeline", json=new)
    assert r.status_code == 200
    assert (await client.get("/api/settings")).json()["pipeline"]["max_review_rounds"] == 3


async def test_settings_validation(client):
    assert (await client.put("/api/settings/nope", json={})).status_code == 404
    assert (await client.put("/api/settings/pipeline", json=[1, 2])).status_code == 422


async def test_effective_budgets_fall_back_to_env(client):
    b = (await client.get("/api/settings/effective-budgets")).json()
    assert b["daily_token_budget"] > 0
    await client.put(
        "/api/settings/budgets", json={"daily_token_budget": 1234, "daily_opus_token_budget": None}
    )
    b2 = (await client.get("/api/settings/effective-budgets")).json()
    assert b2["daily_token_budget"] == 1234
    assert b2["daily_opus_token_budget"] == b["daily_opus_token_budget"]


async def test_emit_publishes_after_commit(session, fake_redis):
    e = emit(session, "test.happened", actor="system", message="hello", data={"x": 1})
    assert fake_redis.published == []  # nothing before commit
    await commit(session)
    assert e.id is not None
    channel, raw = fake_redis.published[0]
    assert channel == EVENTS_CHANNEL
    payload = json.loads(raw)
    assert payload["type"] == "test.happened" and payload["id"] == e.id and payload["ts"]


async def test_redis_down_does_not_break_writes(client, session, fake_redis, git_repo):
    fake_redis.fail = True
    r = await client.post("/api/projects", json={"name": "P", "repo_path": str(git_repo)})
    assert r.status_code == 201
    events = (await client.get("/api/events")).json()
    assert events[0]["type"] == "project.created"


async def test_events_api_filters(client, git_repo):
    p1 = (await client.post("/api/projects", json={"name": "A", "repo_path": str(git_repo)})).json()
    await client.post("/api/projects", json={"name": "B", "repo_path": str(git_repo)})
    await client.put("/api/settings/standup", json={"enabled": False, "time": "09:00"})

    all_events = (await client.get("/api/events")).json()
    assert [e["type"] for e in all_events] == [
        "setting.updated",
        "project.created",
        "project.created",
    ]
    only_p1 = (await client.get(f"/api/events?project_id={p1['id']}")).json()
    assert len(only_p1) == 1
    newer = (await client.get(f"/api/events?after_id={all_events[-1]['id']}")).json()
    assert len(newer) == 2
    settings_only = (await client.get("/api/events?type_prefix=setting.")).json()
    assert len(settings_only) == 1


async def test_health_reports_components(client, fake_redis):
    r = (await client.get("/health")).json()
    assert r == {"api": "ok", "db": "ok", "redis": "ok"}
    fake_redis.fail = True
    assert (await client.get("/health")).json()["redis"].startswith("error")
