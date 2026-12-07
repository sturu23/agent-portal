"""Wiki: the Librarian runs once for new work; explanations are asked once; the API edits."""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

import pytest

from app.config import get_settings
from app.core import wiki
from app.core.events import commit
from app.core.providers.base import Outcome, RunRequest, RunResult
from app.core.settings_store import get_setting, set_setting
from app.db.enums import RunKind, RunStatus, TaskStatus
from app.db.models import Project, Run, Task
from app.db.session import get_sessionmaker
from app.worker.engine import Worker


@dataclass
class WikiProvider:
    requests: list[RunRequest] = field(default_factory=list)
    kind = "claude_code"

    async def run(self, req, on_step, should_cancel) -> RunResult:
        self.requests.append(req)
        if req.result_schema is wiki.EXPLAIN_SCHEMA:
            result = {"status": "done", "explanation": "simple words"}
        else:
            result = {"status": "done", "overview": "# Shop", "how_it_works": "It sells."}
        return RunResult(outcome=Outcome.SUCCEEDED, result=result)


@pytest.fixture(autouse=True)
def worktree_root(monkeypatch, tmp_path) -> Path:
    root = tmp_path / "worktrees"
    monkeypatch.setattr(get_settings(), "worktree_root", str(root))
    return root


@pytest.fixture
async def done_task(session) -> Task:
    project = Project(name="Shop", slug="shop", repo_path="x")
    session.add(project)
    await session.flush()
    task = Task(
        project_id=project.id,
        title="Items",
        status=TaskStatus.DONE,
        completed_at=datetime.now(UTC),
    )
    session.add(task)
    await session.flush()
    session.add(
        Run(
            task_id=task.id,
            project_id=project.id,
            kind=RunKind.DEV,
            provider="claude_code",
            model="m",
            status=RunStatus.SUCCEEDED,
            result={"knowledge_notes": "GET /items lists items"},
        )
    )
    cfg = await get_setting(session, "wiki")
    await set_setting(session, "wiki", {**cfg, "enabled": True})
    await commit(session)
    return task


async def tick(provider) -> None:
    w = Worker(lambda: provider, get_sessionmaker())
    await asyncio.gather(*await w.tick())


async def test_librarian_writes_pages_once(client, session, done_task):
    provider = WikiProvider()
    await tick(provider)
    await tick(provider)

    assert len(provider.requests) == 1
    assert "GET /items" in provider.requests[0].prompt and provider.requests[0].tools == []
    r = await client.get("/api/knowledge/pages", params={"project_id": done_task.project_id})
    assert {p["slug"] for p in r.json()} == {"overview", "how-it-works"}


async def test_explanation_is_written_once_and_editable(client, session, done_task):
    cfg = await get_setting(session, "wiki")
    await set_setting(session, "wiki", {**cfg, "enabled": False})
    await commit(session)
    provider = WikiProvider()
    first = await client.post("/api/knowledge/explain", json={"task_id": done_task.id})
    assert first.json()["pending"] is True
    await tick(provider)
    again = await client.post("/api/knowledge/explain", json={"task_id": done_task.id})
    await tick(provider)

    assert len(provider.requests) == 1
    assert again.json()["body"] == "simple words"
    page_id = again.json()["id"]
    r = await client.put(f"/api/knowledge/pages/{page_id}", json={"title": "t", "body": "mine"})
    assert r.json()["version"] == 2
    history = (await client.get(f"/api/knowledge/pages/{page_id}/revisions")).json()
    assert [h["body"] for h in history] == ["mine", "simple words"]


async def test_decisions_and_changelog(client, done_task):
    base = f"/api/knowledge/projects/{done_task.project_id}"
    await client.post(f"{base}/decisions", json={"decision": "Use SQLite", "reason": "small"})
    data = (await client.get(base)).json()

    assert data["decisions"][0]["decision"] == "Use SQLite"
    assert data["changelog"][0]["title"] == "Items"
