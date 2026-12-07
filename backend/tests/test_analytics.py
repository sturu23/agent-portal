"""Efficiency numbers, router advice and project health from stored runs."""

from datetime import UTC, datetime

from sqlalchemy import select

from app.core.events import commit
from app.db.enums import RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Project, Run, Task


async def test_efficiency_and_overview(client, session):
    dev = await session.scalar(select(Agent.id).where(Agent.key == "backend_dev"))
    project = Project(name="Shop", slug="shop", repo_path="x")
    session.add(project)
    await session.flush()
    done = Task(
        project_id=project.id,
        title="Items",
        status=TaskStatus.DONE,
        complexity=3,
        completed_at=datetime.now(UTC),
    )
    stuck = Task(
        project_id=project.id, title="Cart", status=TaskStatus.BLOCKED, blocked_reason="no web"
    )
    session.add_all([done, stuck])
    await session.flush()

    def run(task, status, tokens):
        return Run(
            task_id=task.id,
            project_id=project.id,
            agent_id=dev,
            kind=RunKind.DEV,
            provider="claude_code",
            model="claude-sonnet-5-5",
            status=status,
            input_tokens=tokens,
            cache_read_tokens=1000,
        )

    session.add_all([run(done, RunStatus.SUCCEEDED, 400) for _ in range(5)])
    session.add(run(stuck, RunStatus.FAILED, 900))
    await commit(session)

    e = (await client.get("/api/analytics/efficiency")).json()
    assert e["tokens"] == 5 * 500 + 1000
    assert e["wasted_tokens"] == 1000
    assert e["tokens_per_done_task"] == 2500
    assert e["top_tasks"][0]["id"] == done.id
    assert "claude-haiku-5-5" in e["advice"][0]

    o = (await client.get("/api/analytics/overview")).json()
    mine = o["projects"][0]
    assert (mine["done"], mine["total"], mine["health"]) == (1, 2, 90)
    assert mine["standup"]["finished"] == ["Items"]
    assert mine["standup"]["blocked"] == ["Cart: no web"]
