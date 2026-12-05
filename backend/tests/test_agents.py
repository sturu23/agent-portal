from sqlalchemy import select

from app.db.models import Event
from app.seed.runner import load_prompt

NEW_AGENT = {
    "key": "mobile_dev",
    "name": "Mobile Developer",
    "role": "React Native",
    "system_prompt": "Be brief.",
    "default_model": "claude-sonnet-5-5",
    "allowed_models": ["claude-haiku-5-5", "claude-sonnet-5-5"],
    "allowed_tools": ["Read", "Edit"],
    "can_delegate_to": ["qa", "reviewer"],
}


async def _agent(client, key: str) -> dict:
    agents = (await client.get("/api/agents")).json()
    return next(a for a in agents if a["key"] == key)


async def test_seeded_team(client):
    agents = (await client.get("/api/agents")).json()
    assert len(agents) == 12
    enabled = {a["key"] for a in agents if a["enabled"]}
    assert enabled == {"cto", "backend_dev", "frontend_dev", "reviewer", "qa"}
    cto = await _agent(client, "cto")
    assert len(cto["can_delegate_to"]) == 11
    assert cto["system_prompt"] == load_prompt("cto")
    assert all(a["is_seed"] for a in agents)
    researcher = await _agent(client, "researcher")
    assert researcher["default_model"] == "claude-haiku-5-5"
    # CLAUDE_CODE_MAX_OUTPUT_TOKENS per run
    limits = {a["key"]: a["max_output_tokens"] for a in agents}
    assert limits["cto"] == limits["backend_dev"] == limits["frontend_dev"] == 8000
    assert limits["qa"] == 8000 and limits["reviewer"] == 3000
    turns = {a["key"]: a["max_turns"] for a in agents}
    assert turns["backend_dev"] == turns["frontend_dev"] == turns["qa"] == turns["devops"] == 12
    assert turns["reviewer"] == turns["security"] == 5 and turns["cto"] == 3


async def test_create_custom_agent(client):
    r = await client.post("/api/agents", json=NEW_AGENT)
    assert r.status_code == 201, r.text
    a = r.json()
    assert a["can_delegate_to"] == ["qa", "reviewer"]
    assert a["is_seed"] is False
    assert (await client.post("/api/agents", json=NEW_AGENT)).status_code == 409


async def test_create_validation(client):
    bad = [
        {**NEW_AGENT, "key": "Bad Key"},
        {**NEW_AGENT, "default_model": "claude-opus-5-5"},  # not in allowed_models
        {**NEW_AGENT, "allowed_models": ["gpt-4"]},
        {**NEW_AGENT, "allowed_models": []},
        {**NEW_AGENT, "can_delegate_to": ["mobile_dev"]},  # self
        {**NEW_AGENT, "max_turns": 0},
    ]
    for body in bad:
        assert (await client.post("/api/agents", json=body)).status_code == 422, body
    r = await client.post("/api/agents", json={**NEW_AGENT, "can_delegate_to": ["ghost"]})
    assert r.status_code == 422
    assert "ghost" in r.json()["detail"]


async def test_update_delegates_and_models(client):
    dev = await _agent(client, "backend_dev")
    r = await client.patch(
        f"/api/agents/{dev['id']}", json={"can_delegate_to": ["qa", "docs_writer"]}
    )
    assert r.json()["can_delegate_to"] == ["docs_writer", "qa"]

    r = await client.patch(
        f"/api/agents/{dev['id']}", json={"allowed_models": ["claude-haiku-5-5"]}
    )
    assert r.status_code == 422  # default sonnet would no longer be allowed
    r = await client.patch(
        f"/api/agents/{dev['id']}",
        json={"allowed_models": ["claude-haiku-5-5"], "default_model": "claude-haiku-5-5"},
    )
    assert r.status_code == 200
    r = await client.patch(f"/api/agents/{dev['id']}", json={"can_delegate_to": ["backend_dev"]})
    assert r.status_code == 422


async def test_prompt_edit_and_reset(client):
    dev = await _agent(client, "backend_dev")
    r = await client.patch(f"/api/agents/{dev['id']}", json={"system_prompt": "Custom."})
    assert r.json()["prompt_customized"] is True
    r = await client.post(f"/api/agents/{dev['id']}/reset-prompt")
    assert r.json()["system_prompt"] == load_prompt("backend_dev")
    assert r.json()["prompt_customized"] is False

    custom = (await client.post("/api/agents", json=NEW_AGENT)).json()
    assert (await client.post(f"/api/agents/{custom['id']}/reset-prompt")).status_code == 422


async def test_delete_rules(client):
    cto = await _agent(client, "cto")
    assert (await client.delete(f"/api/agents/{cto['id']}")).status_code == 409
    custom = (await client.post("/api/agents", json=NEW_AGENT)).json()
    assert (await client.delete(f"/api/agents/{custom['id']}")).status_code == 204
    assert (await client.get(f"/api/agents/{custom['id']}")).status_code == 404


async def test_toggle_emits_specific_event(client, session):
    arch = await _agent(client, "architect")
    await client.patch(f"/api/agents/{arch['id']}", json={"enabled": True})
    await client.patch(f"/api/agents/{arch['id']}", json={"enabled": True})  # no change
    await client.patch(f"/api/agents/{arch['id']}", json={"enabled": False, "max_turns": 5})
    types = (await session.scalars(select(Event.type).order_by(Event.id))).all()
    assert types == ["agent.enabled", "agent.updated"]
