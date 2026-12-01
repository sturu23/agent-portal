"""Merge after my approval: rebase + fast-forward main, re-check, conflicts, dirty main."""

import asyncio
import subprocess
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.db.enums import TaskStatus
from app.db.models import Agent, Task
from app.db.session import get_sessionmaker
from app.worker.engine import Worker
from tests.fakes import FakeProvider

S = TaskStatus


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


@pytest.fixture(autouse=True)
def roots(monkeypatch, tmp_path) -> Path:
    monkeypatch.setattr(get_settings(), "worktree_root", str(tmp_path / "worktrees"))
    monkeypatch.setattr(get_settings(), "env_root", str(tmp_path / "envs"))
    return tmp_path


@pytest.fixture
async def project_id(client, git_repo: Path) -> int:
    r = await client.post("/api/projects", json={"name": "Shop", "repo_path": str(git_repo)})
    return r.json()["id"]


@pytest.fixture
async def dev_id(session) -> int:
    return await session.scalar(select(Agent.id).where(Agent.key == "backend_dev"))


async def _task(client, project_id, dev_id, title="Add hello", **kw) -> int:
    body = {"project_id": project_id, "title": title, "assigned_agent_id": dev_id, "run": True}
    r = await client.post("/api/tasks", json={**body, "complexity": 3, "risk": "medium", **kw})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _tick(provider: FakeProvider, n: int = 1) -> None:
    for _ in range(n):
        w = Worker(lambda: provider, get_sessionmaker())
        await asyncio.gather(*await w.tick())


async def _row(session, tid) -> Task:
    session.expire_all()
    return await session.get(Task, tid)


async def _approve(client, tid) -> None:
    aps = (await client.get("/api/approvals", params={"status": "pending", "kind": "merge"})).json()
    ap = next(a for a in aps if a["task_id"] == tid)
    r = await client.post(f"/api/approvals/{ap['id']}/decide", json={"approve": True})
    assert r.status_code == 200, r.text


async def test_approved_task_is_fast_forwarded_into_main(
    client, session, project_id, dev_id, git_repo
):
    a = await _task(client, project_id, dev_id)
    b = await _task(client, project_id, dev_id, "Next", depends_on=[a])
    p = FakeProvider()
    await _tick(p, 3)  # dev, checks, review -> awaiting approval
    task = await _row(session, a)
    branch, wt = task.branch, Path(task.worktree_path)
    assert task.status == S.AWAITING_APPROVAL and (await _row(session, b)).status == S.BACKLOG

    await _approve(client, a)
    await _tick(p)  # merge
    task = await _row(session, a)
    assert task.status == S.DONE and task.merged_sha == git(git_repo, "rev-parse", "main")
    assert (git_repo / "hello.txt").read_text() == "hi\n"  # my checkout fast-forwarded
    assert git(git_repo, "log", "--merges", "--oneline") == ""  # linear history
    assert not wt.exists() and git(git_repo, "branch", "--list", branch) == ""
    assert task.worktree_path is None

    # dependent starts now, from the merged main
    assert (await _row(session, b)).status == S.READY
    await _tick(FakeProvider(write_file="next.txt"))
    wt_b = Path((await _row(session, b)).worktree_path)
    assert (wt_b / "hello.txt").is_file()


async def test_approve_all_merges(client, session, project_id, dev_id, git_repo):
    t1 = await _task(client, project_id, dev_id, "One")
    await _tick(FakeProvider(write_file="one.txt"), 3)
    t2 = await _task(client, project_id, dev_id, "Two")
    await _tick(FakeProvider(write_file="two.txt"), 3)
    r = await client.post("/api/approvals/approve-all", json={"kind": "merge"})
    assert len(r.json()["approved"]) == 2
    await _tick(FakeProvider(), 4)  # t1 merge; t2 rebased -> checks -> merge
    assert (await _row(session, t1)).status == S.DONE
    assert (await _row(session, t2)).status == S.DONE
    assert {"one.txt", "two.txt"} <= set(git(git_repo, "ls-files").splitlines())
    assert git(git_repo, "log", "--merges", "--oneline") == ""


async def test_main_moved_rebases_and_rechecks_before_merge(
    client, session, project_id, dev_id, git_repo
):
    tid = await _task(client, project_id, dev_id)
    p = FakeProvider()
    await _tick(p, 3)
    (git_repo / "other.txt").write_text("from me\n")
    git(git_repo, "add", ".")
    git(git_repo, "commit", "-m", "my own change")

    await _approve(client, tid)
    await _tick(p)  # rebase -> main moved since checks -> checks again
    task = await _row(session, tid)
    assert task.status == S.CHECKS and task.merge_approved_at is not None
    await _tick(p)  # checks pass -> back to awaiting approval, still approved
    assert (await _row(session, tid)).status == S.AWAITING_APPROVAL
    await _tick(p)  # merge
    assert (await _row(session, tid)).status == S.DONE
    log = git(git_repo, "log", "--format=%s", "main").splitlines()
    assert log[0].startswith(f"task #{tid}") and log[1] == "my own change"
    assert len(p.review_requests) == 1  # no second review for a clean rebase


async def test_dirty_main_checkout_blocks_until_i_clean_it(
    client, session, project_id, dev_id, git_repo
):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(), 3)
    (git_repo / "README.md").write_text("my unsaved work\n")
    await _approve(client, tid)
    await _tick(FakeProvider())
    task = await _row(session, tid)
    assert task.status == S.BLOCKED and task.blocked_stage == "merge"
    assert "uncommitted changes" in task.blocked_reason
    assert (git_repo / "README.md").read_text() == "my unsaved work\n"  # untouched

    git(git_repo, "checkout", "--", "README.md")
    assert (await client.post(f"/api/tasks/{tid}/run")).json()["status"] == "awaiting_approval"
    await _tick(FakeProvider())
    assert (await _row(session, tid)).status == S.DONE


async def test_conflict_goes_back_to_developer_then_merges(
    client, session, project_id, dev_id, git_repo
):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(), 3)
    (git_repo / "hello.txt").write_text("conflicting\n")
    git(git_repo, "add", ".")
    git(git_repo, "commit", "-m", "conflicting hello")

    await _approve(client, tid)
    await _tick(FakeProvider())
    task = await _row(session, tid)
    assert task.status == S.READY and task.feedback_kind == "conflict"
    assert "hello.txt" in task.feedback and task.merge_approved_at is None
    assert "<<<<<<<" in (Path(task.worktree_path) / "hello.txt").read_text()

    p = FakeProvider()  # the developer resolves (writes the file again)
    await _tick(p, 3)  # dev (completes the merge), checks, review
    assert "merge conflict with main" in p.requests[0].prompt
    assert (await _row(session, tid)).status == S.AWAITING_APPROVAL
    await _approve(client, tid)  # new code, new approval
    await _tick(p)
    task = await _row(session, tid)
    assert task.status == S.DONE, (task.blocked_reason, task.feedback)
    assert (git_repo / "hello.txt").read_text() == "hi\n"


async def test_main_not_checked_out_is_updated_by_ref(
    client, session, project_id, dev_id, git_repo
):
    git(git_repo, "checkout", "-b", "my-feature")
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(), 3)
    await _approve(client, tid)
    await _tick(FakeProvider())
    task = await _row(session, tid)
    assert task.status == S.DONE
    assert git(git_repo, "rev-parse", "main") == task.merged_sha
    assert git(git_repo, "rev-parse", "--abbrev-ref", "HEAD") == "my-feature"


async def test_unresolved_conflict_markers_are_never_committed(
    client, session, project_id, dev_id, git_repo
):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(), 3)
    (git_repo / "hello.txt").write_text("conflicting\n")
    git(git_repo, "add", ".")
    git(git_repo, "commit", "-m", "conflicting hello")
    await _approve(client, tid)
    await _tick(FakeProvider())  # conflict -> back to the developer
    await _tick(FakeProvider(write_file=None))  # developer leaves the markers
    task = await _row(session, tid)
    assert task.status == S.BLOCKED and "unresolved conflict markers" in task.blocked_reason
