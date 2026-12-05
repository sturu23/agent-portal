"""Quick mode: one instruction → Sonnet dev run → checks → Haiku review → auto-merge."""

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import queue, quick
from app.core.proc import run_cmd
from app.core.providers.base import Outcome
from app.db.enums import PlanStatus, RunKind, TaskStatus
from app.db.models import Agent, Approval, Event, Plan, Run, Task
from app.db.session import get_sessionmaker
from app.worker.engine import Worker
from tests.fakes import FakeProvider

S = TaskStatus


@pytest.fixture(autouse=True)
def roots(monkeypatch, tmp_path) -> Path:
    monkeypatch.setattr(get_settings(), "worktree_root", str(tmp_path / "worktrees"))
    monkeypatch.setattr(get_settings(), "env_root", str(tmp_path / "envs"))
    return tmp_path


@pytest.fixture
async def project_id(client, git_repo: Path) -> int:
    r = await client.post("/api/projects", json={"name": "Shop", "repo_path": str(git_repo)})
    return r.json()["id"]


async def _quick(client, project_id, text="Add a hello file\nIt should say hi.") -> int:
    r = await client.post(f"/api/projects/{project_id}/quick", json={"instruction": text})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _tick(provider: FakeProvider, n: int = 1) -> None:
    for _ in range(n):
        w = Worker(lambda: provider, get_sessionmaker())
        await asyncio.gather(*await w.tick())


async def _row(session, model, id_):
    session.expire_all()
    return await session.get(model, id_)


async def _wait_run(session, tid: int) -> int:
    for _ in range(100):
        session.expire_all()
        run_id = await session.scalar(
            select(Run.id).where(Run.task_id == tid, Run.kind == RunKind.DEV)
        )
        if run_id:
            return run_id
        await asyncio.sleep(0.05)
    raise AssertionError("no run started")


async def test_quick_change_runs_end_to_end_and_merges(client, session, project_id, git_repo):
    tid = await _quick(client, project_id)
    task = await _row(session, Task, tid)
    assert task.quick and task.status == S.READY and task.title == "Add a hello file"
    assert task.description.endswith("It should say hi.")

    p = FakeProvider()
    await _tick(p)  # developer
    task = await _row(session, Task, tid)
    assert task.status == S.CHECKS and task.model_chosen == "claude-sonnet-5-5"
    assert p.helper_requests == []  # no classifier, no CTO
    assert "Quick change: make it directly" in p.requests[0].prompt
    assert (await client.get(f"/api/quick/{tid}")).json()["stage"] == "checks"

    await _tick(p, 2)  # checks, review (Haiku)
    task = await _row(session, Task, tid)
    assert task.status == S.AWAITING_APPROVAL and task.merge_approved_at is not None
    assert p.review_requests[0].model == "claude-haiku-5-5"
    assert (await session.scalars(select(Approval))).all() == []  # no merge gate

    await _tick(p)  # merge
    task = await _row(session, Task, tid)
    assert task.status == S.DONE and task.merged_sha
    log = await run_cmd(["git", "log", "--oneline", "main"], cwd=git_repo)
    assert f"task #{tid}" in log.out

    out = (await client.get("/api/quick", params={"project_id": project_id})).json()
    assert [q["id"] for q in out] == [tid]
    q = out[0]
    assert q["stage"] == "merged" and q["finished"] and q["tokens"] > 0
    assert q["effective_tokens"] < q["tokens"]  # cache reads at 10%
    assert [r["kind"] for r in q["runs"]] == ["dev", "review"]


async def test_quick_task_takes_its_own_slot_while_plan_work_runs(client, session, project_id):
    dev = await session.scalar(select(Agent.id).where(Agent.key == "backend_dev"))
    body = {"project_id": project_id, "title": "Long work", "assigned_agent_id": dev}
    r = await client.post("/api/tasks", json={**body, "run": True, "complexity": 3, "risk": "low"})
    normal = r.json()["id"]
    p = FakeProvider(wait_for_cancel=True)
    w = Worker(lambda: p, get_sessionmaker())
    first = await w.tick()  # the one normal slot is now busy
    normal_run = await _wait_run(session, normal)

    tid = await _quick(client, project_id)
    second = await w.tick()
    assert tid in w.running and tid in w.quick_ids
    quick_run = await _wait_run(session, tid)
    for run_id in (normal_run, quick_run):
        await client.post(f"/api/runs/{run_id}/cancel")
    await asyncio.gather(*first, *second)
    assert not w.quick_ids


async def test_quick_tasks_come_first_in_the_queue():
    assert queue.score(5, 99, S.READY, quick=True) < queue.score(1, 1, S.AWAITING_APPROVAL)


async def test_too_big_becomes_a_goal(client, session, project_id):
    tid = await _quick(client, project_id, "Rewrite the whole shop in Rust")
    result = {
        "status": "blocked",
        "summary": "needs a new architecture",
        "files_changed": [],
        "next_steps": [],
        "knowledge_notes": "",
        "cause": "too_big",
    }
    await _tick(FakeProvider(outcome=Outcome.AGENT_BLOCKED, result=result, write_file=None))
    task = await _row(session, Task, tid)
    assert task.status == S.CANCELLED and not task.needs_triage
    plan = await session.scalar(select(Plan).where(Plan.project_id == project_id))
    assert plan.status == PlanStatus.QUEUED and plan.goal == "Rewrite the whole shop in Rust"
    q = (await client.get(f"/api/quick/{tid}")).json()
    assert q["stage"] == "converted" and q["plan_id"] == plan.id


async def test_quick_failures_block_without_cto_triage(client, session, project_id):
    tid = await _quick(client, project_id)
    result = {"status": "partial", "summary": "half", "files_changed": [], "next_steps": []}
    await _tick(FakeProvider(outcome=Outcome.FAILED, result={**result, "knowledge_notes": ""}))
    task = await _row(session, Task, tid)
    assert task.status == S.BLOCKED and not task.needs_triage


async def test_stop_and_retry_with_my_note(client, session, project_id):
    tid = await _quick(client, project_id)
    p = FakeProvider(wait_for_cancel=True)
    w = Worker(lambda: p, get_sessionmaker())
    started = await w.tick()
    run_id = await _wait_run(session, tid)
    r = await client.post(f"/api/tasks/{tid}/retry", json={"note": "Say bonjour instead"})
    assert r.json() == {"task_id": tid, "result": "stopping"}
    await asyncio.gather(*started)

    task = await _row(session, Task, tid)
    assert task.status == S.READY and task.feedback_kind == "note" and task.dev_runs == 0
    assert task.feedback.startswith("Say bonjour instead")
    branch_log = await run_cmd(
        ["git", "log", "--oneline", "-1", task.branch], cwd=task.worktree_path
    )
    assert "work in progress" in branch_log.out  # the stopped run's work is kept

    p2 = FakeProvider()
    await _tick(p2)
    prompt = p2.requests[0].prompt
    assert "the project owner stopped your previous run and left this note" in prompt
    assert "Say bonjour instead" in prompt
    assert (await _row(session, Run, run_id)).status == "cancelled"
    types = (await session.scalars(select(Event.type).where(Event.task_id == tid))).all()
    assert "run.cancel_requested" in types


async def test_retry_with_note_requeues_an_idle_blocked_task(client, session, project_id):
    tid = await _quick(client, project_id)
    task = await _row(session, Task, tid)
    from app.core import tasks as task_core

    task_core.change_status(session, task, S.IN_PROGRESS, actor="test")
    task_core.change_status(session, task, S.BLOCKED, actor="test", reason="stuck")
    task.dev_runs = 3
    await session.commit()
    r = await client.post(f"/api/tasks/{tid}/retry", json={"note": "try the other file"})
    assert r.json()["result"] == "requeued"
    task = await _row(session, Task, tid)
    assert task.status == S.READY and task.dev_runs == 0 and "other file" in task.feedback
    bad = await client.post(f"/api/tasks/{tid}/retry", json={"note": "  "})
    assert bad.status_code == 422


def test_title_from_instruction():
    assert quick.title_from("  fix   the\tbutton \nmore") == "fix the button"
    long = quick.title_from("word " * 40)
    assert len(long) <= quick.TITLE_MAX and long.endswith("…")
