"""Task pipeline: developer -> checks -> review -> awaiting my approval (spec 5).

Real git repos and real check commands; the provider is scripted (no tokens).
"""

import asyncio
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import envs, router
from app.core.proc import run_cmd
from app.db.enums import RunKind, TaskStatus
from app.db.models import Agent, Approval, Event, Project, Run, Task
from app.db.session import get_sessionmaker
from app.worker import pipeline
from app.worker.engine import Worker
from tests.fakes import FakeProvider

S = TaskStatus
FAIL_CHECK = {"name": "unit", "cmd": ["python", "-c", "import sys; print('boom'); sys.exit(1)"]}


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
    body = {
        "project_id": project_id,
        "title": title,
        "assigned_agent_id": dev_id,
        "acceptance_criteria": ["hello.txt exists"],
        "run": True,
        "complexity": 3,
        "risk": "medium",
    }
    r = await client.post("/api/tasks", json={**body, **kw})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _tick(provider: FakeProvider, n: int = 1) -> None:
    for _ in range(n):
        w = Worker(lambda: provider, get_sessionmaker())
        await asyncio.gather(*await w.tick())


async def _task_row(session, tid) -> Task:
    session.expire_all()
    return await session.get(Task, tid)


async def _set_config(session, project_id, **config) -> None:
    p = await session.get(Project, project_id)
    p.config = {**(p.config or {}), **config}
    await session.commit()


async def test_happy_path_reaches_merge_approval(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    p = FakeProvider()
    await _tick(p)  # developer
    assert (await _task_row(session, tid)).status == S.CHECKS
    await _tick(p)  # checks (none detected in this repo: passes)
    task = await _task_row(session, tid)
    assert task.status == S.REVIEW and task.checks_output == "no checks configured or detected"
    assert task.checks_base_sha
    await _tick(p)  # reviewer
    task = await _task_row(session, tid)
    assert task.status == S.AWAITING_APPROVAL and task.merge_approved_at is None

    req = p.review_requests[0]
    assert "+hi" in req.prompt and "- hello.txt exists" in req.prompt
    assert "Review round 1 of 2" in req.prompt and req.tools == ["Read"]
    assert "Changed files: hello.txt" in req.prompt and "approve and list them" in req.prompt
    assert req.max_output_tokens == 3000  # reviewer limit
    review = await session.scalar(select(Run).where(Run.kind == RunKind.REVIEW))
    assert review.result["status"] == "approved" and review.files_changed == ["hello.txt"]

    ap = (await client.get("/api/approvals", params={"status": "pending"})).json()
    assert [(a["kind"], a["task_id"]) for a in ap] == [("merge", tid)]
    assert ap[0]["payload"]["files_changed"] == ["hello.txt"]
    assert ap[0]["task_title"] == "Add hello"


async def test_check_failure_goes_back_to_developer_then_same_error_blocks(
    client, session, project_id, dev_id
):
    await _set_config(session, project_id, checks=[FAIL_CHECK])
    tid = await _task(client, project_id, dev_id)
    p = FakeProvider()
    await _tick(p, 2)  # developer, checks
    task = await _task_row(session, tid)
    assert task.status == S.READY and task.feedback_kind == "checks"
    assert "boom" in task.feedback and task.check_attempts == 1
    assert p.review_requests == []  # reviewer not called on failing checks

    await _tick(p)  # developer again, with the check output
    assert "Fix this first (automated checks failed)" in p.requests[1].prompt
    assert "boom" in p.requests[1].prompt
    await _tick(p)  # same failure again
    task = await _task_row(session, tid)
    assert task.status == S.BLOCKED and task.blocked_stage == "dev"
    assert "same check error twice" in task.blocked_reason


async def test_environment_error_blocks_without_bothering_the_agent(
    client, session, project_id, dev_id, monkeypatch
):
    await _set_config(session, project_id, checks=[FAIL_CHECK])

    async def broken(*a, **kw):
        raise envs.EnvError("pip install for repo root failed: no network")

    real = envs.prepare
    monkeypatch.setattr(envs, "prepare", broken)
    tid = await _task(client, project_id, dev_id)
    p = FakeProvider()
    await _tick(p, 2)
    task = await _task_row(session, tid)
    assert task.status == S.BLOCKED and task.blocked_stage == "checks"
    assert task.blocked_reason.startswith("environment error") and task.feedback is None
    types = (await session.scalars(select(Event.type).where(Event.task_id == tid))).all()
    assert "env.error" in types

    # fixed my environment -> "Run" resumes at the checks, no new developer run
    monkeypatch.setattr(envs, "prepare", real)
    await _set_config(session, project_id, checks=[])
    assert (await client.post(f"/api/tasks/{tid}/run")).json()["status"] == "checks"
    await _tick(p)
    assert (await _task_row(session, tid)).status == S.REVIEW
    assert len(p.requests) == 1


async def test_review_rejections_loop_then_block_after_two_rounds(
    client, session, project_id, dev_id
):
    tid = await _task(client, project_id, dev_id)
    p = FakeProvider(verdicts=["rejected", "rejected"])
    await _tick(p, 3)  # dev, checks, review (rejected)
    task = await _task_row(session, tid)
    assert task.status == S.READY and task.review_round == 1 and task.feedback_kind == "review"
    assert "hello.txt:1 say hello properly" in task.feedback

    await _tick(p)  # dev with review notes
    assert "Fix this first (code review rejected it)" in p.requests[1].prompt
    await _tick(p, 2)  # checks, review round 2 (rejected)
    assert "Review round 2 of 2" in p.review_requests[1].prompt
    task = await _task_row(session, tid)
    assert task.status == S.BLOCKED and "2 review rounds" in task.blocked_reason

    # my call: run again -> fresh rounds, developer gets the last notes
    await client.post(f"/api/tasks/{tid}/run")
    task = await _task_row(session, tid)
    assert task.status == S.READY and task.review_round == 0 and task.feedback


async def test_sensitive_task_also_gets_security_review(client, session, project_id, dev_id):
    sec = await session.scalar(select(Agent).where(Agent.key == "security"))
    sec.enabled = True
    await session.commit()
    tid = await _task(client, project_id, dev_id, labels=["sensitive"])
    p = FakeProvider()
    await _tick(p, 3)  # dev, checks, review
    assert (await _task_row(session, tid)).status == S.REVIEW
    await _tick(p)  # security review
    assert (await _task_row(session, tid)).status == S.AWAITING_APPROVAL
    assert "Focus only on auth" in p.review_requests[1].prompt
    kinds = (await session.scalars(select(Run.kind).where(Run.task_id == tid))).all()
    assert sorted(kinds) == sorted([RunKind.DEV, RunKind.REVIEW, RunKind.SECURITY])


async def test_no_changes_means_done_and_dependents_start(client, session, project_id, dev_id):
    a = await _task(client, project_id, dev_id, "Research")
    b = await _task(client, project_id, dev_id, "Build", depends_on=[a])
    await _tick(FakeProvider(write_file=None))
    task = await _task_row(session, a)
    assert task.status == S.DONE and task.worktree_path is None
    assert (await _task_row(session, b)).status == S.READY


async def test_rejecting_the_merge_sends_my_note_to_the_developer(
    client, session, project_id, dev_id
):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(), 3)
    ap = (await client.get("/api/approvals", params={"status": "pending"})).json()[0]
    r = await client.post(
        f"/api/approvals/{ap['id']}/decide", json={"approve": False, "note": "Use a greeting"}
    )
    assert r.json()["status"] == "rejected"
    task = await _task_row(session, tid)
    assert task.status == S.READY and task.feedback == "Use a greeting"


async def test_cancel_while_queued_between_stages(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(), 3)  # awaiting approval, merge approval pending
    r = await client.post(f"/api/tasks/{tid}/cancel")
    assert r.json()["status"] == "cancelled"
    ap = await session.scalar(select(Approval).where(Approval.task_id == tid))
    await session.refresh(ap)
    assert ap.status == "rejected" and ap.note == "task cancelled"

    t2 = await _task(client, project_id, dev_id, "Two")
    await _tick(FakeProvider(), 2)  # dev, checks -> review (queued, nothing running)
    assert (await _task_row(session, t2)).status == S.REVIEW
    assert (await client.post(f"/api/tasks/{t2}/cancel")).json()["status"] == "cancelled"


async def test_check_byproducts_are_never_committed(client, session, project_id, dev_id, git_repo):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider())
    task = await _task_row(session, tid)
    wt = Path(task.worktree_path)
    (wt / "__pycache__").mkdir()
    (wt / "__pycache__" / "x.pyc").write_bytes(b"\0")
    (wt / "node_modules").mkdir()
    (wt / "node_modules" / "y.js").write_text("y")
    from app.core import git_ops

    sha = await git_ops.commit_all(git_ops.Worktree(wt, task.branch, "main"), "test")
    assert sha is None  # nothing to commit: only byproducts changed
    files = await run_cmd(["git", "ls-tree", "-r", "--name-only", task.branch], cwd=git_repo)
    assert files.out.splitlines() == ["README.md", "hello.txt"]


def test_review_model_uses_haiku_for_simple_tasks():
    agent = Agent(name="reviewer", default_model=router.SONNET, allowed_models=[])
    pipe = {"cheap_review_max_complexity": 2}
    simple, hard = Task(complexity=2), Task(complexity=3)
    assert pipeline.review_model(agent, simple, RunKind.REVIEW, pipe)[0] == router.HAIKU
    assert pipeline.review_model(agent, hard, RunKind.REVIEW, pipe)[0] == router.SONNET
    assert pipeline.review_model(agent, Task(), RunKind.REVIEW, pipe)[0] == router.SONNET
    assert pipeline.review_model(agent, simple, RunKind.SECURITY, pipe)[0] == router.SONNET
    off = {"cheap_review_max_complexity": None}
    assert pipeline.review_model(agent, simple, RunKind.REVIEW, off)[0] == router.SONNET
    agent.allowed_models = [router.SONNET]
    assert pipeline.review_model(agent, simple, RunKind.REVIEW, pipe)[0] == router.SONNET


async def test_simple_task_gets_haiku_and_minor_notes_approve(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    p = FakeProvider(verdicts=["notes"])
    await _tick(p, 2)  # developer, checks
    task = await _task_row(session, tid)
    task.complexity = 1
    await session.commit()
    await _tick(p)  # reviewer
    task = await _task_row(session, tid)
    assert task.status == S.AWAITING_APPROVAL and task.review_round == 0
    assert p.review_requests[0].model == router.HAIKU
    review = await session.scalar(select(Run).where(Run.kind == RunKind.REVIEW))
    assert review.model == router.HAIKU and "Haiku reviewer" in review.model_reason
    ev = await session.scalar(select(Event).where(Event.type == "review.finished"))
    assert ev.data["notes"] == ["hello.txt:1 say hello properly"] and "(1 notes)" in ev.message


async def test_code_quality_failures_escalate_to_opus(client, session, project_id, dev_id):
    await _set_config(session, project_id, checks=[FAIL_CHECK])
    tid = await _task(client, project_id, dev_id)
    p = FakeProvider(verdicts=["rejected"])
    await _tick(p, 2)  # developer (Sonnet), checks fail
    await _set_config(session, project_id, checks=[])
    await _tick(p, 3)  # developer (Sonnet), checks pass, review rejects
    task = await _task_row(session, tid)
    assert task.status == S.READY and task.fail_count_by_model == {"claude-sonnet-5-5": 2}
    await _tick(p)  # third run: two code-quality failures on Sonnet
    assert [r.model for r in p.requests] == ["claude-sonnet-5-5"] * 2 + ["claude-opus-5-5"]
    assert "code-quality failures" in (await _task_row(session, tid)).model_reason
