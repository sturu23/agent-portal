from pathlib import Path

import pytest
from sqlalchemy import select

from app.core import tasks as core
from app.db.enums import RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Event, Run, Task


@pytest.fixture
async def project_id(client, git_repo: Path) -> int:
    r = await client.post("/api/projects", json={"name": "P", "repo_path": str(git_repo)})
    return r.json()["id"]


async def _agent(session, key: str) -> int:
    return await session.scalar(select(Agent.id).where(Agent.key == key))


async def _task(client, project_id, title, **kw) -> dict:
    r = await client.post("/api/tasks", json={"project_id": project_id, "title": title, **kw})
    assert r.status_code == 201, r.text
    return r.json()


async def _force(session, task_id: int, *path: TaskStatus) -> None:
    """Drive a task through valid transitions (as the worker would)."""
    task = await session.get(Task, task_id)
    await session.refresh(task)
    for s in path:
        core.change_status(session, task, s, actor="test")
    await session.commit()


async def test_create_and_run_without_deps_becomes_ready(client, session, project_id):
    dev = await _agent(session, "backend_dev")
    t = await _task(client, project_id, "Add login", assigned_agent_id=dev)
    assert t["status"] == "backlog" and t["scheduled"] is False

    r = await client.post(f"/api/tasks/{t['id']}/run")
    assert r.status_code == 200
    assert r.json()["status"] == "ready" and r.json()["scheduled"] is True

    types = (await session.scalars(select(Event.type).order_by(Event.id))).all()
    assert types[-2:] == ["task.created", "task.status"]


async def test_run_requires_an_agent(client, project_id):
    t = await _task(client, project_id, "No agent")
    r = await client.post(f"/api/tasks/{t['id']}/run")
    assert r.status_code == 422 and "assign an agent" in r.json()["detail"]


async def test_scheduled_task_waits_for_deps_and_is_promoted(client, session, project_id):
    dev = await _agent(session, "backend_dev")
    a = await _task(client, project_id, "A", assigned_agent_id=dev, run=True)
    b = await _task(client, project_id, "B", assigned_agent_id=dev, depends_on=[a["id"]], run=True)
    assert a["status"] == "ready"
    assert b["status"] == "backlog" and b["scheduled"] is True and b["depends_on"] == [a["id"]]

    await _force(session, a["id"], TaskStatus.IN_PROGRESS, TaskStatus.DONE)
    promoted = await core.promote_dependents(session, a["id"])
    await session.commit()
    assert [t.id for t in promoted] == [b["id"]]
    assert (await client.get(f"/api/tasks/{b['id']}")).json()["status"] == "ready"


async def test_unscheduled_dependent_is_not_promoted(client, session, project_id):
    dev = await _agent(session, "backend_dev")
    a = await _task(client, project_id, "A", assigned_agent_id=dev, run=True)
    b = await _task(client, project_id, "B", assigned_agent_id=dev, depends_on=[a["id"]])
    await _force(session, a["id"], TaskStatus.IN_PROGRESS, TaskStatus.DONE)
    assert await core.promote_dependents(session, a["id"]) == []
    assert (await client.get(f"/api/tasks/{b['id']}")).json()["status"] == "backlog"


async def test_duplicate_title_is_rejected_with_existing_id(client, project_id):
    first = await _task(client, project_id, "Build booking API")
    r = await client.post(
        "/api/tasks", json={"project_id": project_id, "title": "build  booking api!"}
    )
    assert r.status_code == 409
    assert r.json()["existing_id"] == first["id"]
    r = await client.post(
        "/api/tasks",
        json={"project_id": project_id, "title": "Build booking API", "allow_duplicate": True},
    )
    assert r.status_code == 201


async def test_cancelled_task_does_not_count_as_duplicate(client, project_id):
    t = await _task(client, project_id, "Old idea")
    await client.post(f"/api/tasks/{t['id']}/transition", json={"status": "cancelled"})
    await _task(client, project_id, "Old idea")


async def test_dependency_cycle_is_rejected(client, project_id):
    a = await _task(client, project_id, "A")
    b = await _task(client, project_id, "B", depends_on=[a["id"]])
    r = await client.patch(f"/api/tasks/{a['id']}", json={"depends_on": [b["id"]]})
    assert r.status_code == 422 and "cycle" in r.json()["detail"]
    r = await client.patch(f"/api/tasks/{a['id']}", json={"depends_on": [a["id"]]})
    assert r.status_code == 422


async def test_dependency_must_be_in_same_project(client, git_repo, project_id):
    other = (
        await client.post("/api/projects", json={"name": "Other", "repo_path": str(git_repo)})
    ).json()["id"]
    x = await _task(client, other, "X")
    r = await client.post(
        "/api/tasks", json={"project_id": project_id, "title": "Y", "depends_on": [x["id"]]}
    )
    assert r.status_code == 422 and "same project" in r.json()["detail"]


async def test_disabled_agent_and_disallowed_model(client, session, project_id):
    researcher = await _agent(session, "researcher")  # disabled by default
    r = await client.post(
        "/api/tasks",
        json={"project_id": project_id, "title": "R", "assigned_agent_id": researcher},
    )
    assert r.status_code == 422 and "disabled" in r.json()["detail"]
    dev = await _agent(session, "backend_dev")
    r = await client.post(
        "/api/tasks",
        json={
            "project_id": project_id,
            "title": "M",
            "assigned_agent_id": dev,
            "model_override": "gpt-4",
        },
    )
    assert r.status_code == 422


async def test_user_transitions(client, session, project_id):
    dev = await _agent(session, "backend_dev")
    t = await _task(client, project_id, "T", assigned_agent_id=dev, run=True)
    r = await client.post(f"/api/tasks/{t['id']}/transition", json={"status": "backlog"})
    assert r.json()["status"] == "backlog" and r.json()["scheduled"] is False
    r = await client.post(f"/api/tasks/{t['id']}/transition", json={"status": "done"})
    assert r.status_code == 422
    r = await client.post(f"/api/tasks/{t['id']}/cancel")
    assert r.json()["status"] == "cancelled"
    r = await client.post(f"/api/tasks/{t['id']}/transition", json={"status": "cancelled"})
    assert r.status_code == 200 and r.json()["status"] == "cancelled"  # idempotent no-op


async def test_running_task_cannot_be_edited_and_cancel_signals_worker(
    client, session, fake_redis, project_id
):
    dev = await _agent(session, "backend_dev")
    t = await _task(client, project_id, "Running", assigned_agent_id=dev, run=True)
    await _force(session, t["id"], TaskStatus.IN_PROGRESS)
    run = Run(
        task_id=t["id"],
        project_id=project_id,
        agent_id=dev,
        kind=RunKind.DEV,
        provider="claude_code",
        model="claude-haiku-5-5",
        status=RunStatus.RUNNING,
    )
    session.add(run)
    await session.commit()

    r = await client.patch(f"/api/tasks/{t['id']}", json={"title": "x"})
    assert r.status_code == 422
    r = await client.post(f"/api/tasks/{t['id']}/cancel")
    assert r.status_code == 200 and r.json()["status"] == "in_progress"  # worker finishes it
    assert fake_redis.kv[f"portal:cancel:{run.id}"] == "cancel_task"


async def test_tasks_of_deleted_project_are_hidden(client, project_id):
    t = await _task(client, project_id, "T")
    await client.delete(f"/api/projects/{project_id}")
    assert (await client.get(f"/api/tasks/{t['id']}")).status_code == 404
    assert (await client.get("/api/tasks")).json() == []
    r = await client.post("/api/tasks", json={"project_id": project_id, "title": "new"})
    assert r.status_code == 404


async def test_list_filters(client, session, project_id):
    dev = await _agent(session, "backend_dev")
    await _task(client, project_id, "One", assigned_agent_id=dev, run=True)
    await _task(client, project_id, "Two")
    r = await client.get("/api/tasks", params={"status": ["ready"]})
    assert [t["title"] for t in r.json()] == ["One"]
    r = await client.get("/api/tasks", params={"project_id": project_id})
    assert len(r.json()) == 2
