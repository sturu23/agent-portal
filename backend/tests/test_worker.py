import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import control, router
from app.core.events import commit
from app.core.proc import run_cmd
from app.core.providers.base import Outcome, RateLimit, RunRequest, RunResult, Step, Usage
from app.core.settings_store import get_setting, set_setting
from app.db.enums import RunKind, RunStatus, StepType, TaskStatus
from app.db.models import Account, Agent, Event, Run, RunStep, Task
from app.db.session import get_sessionmaker
from app.worker.engine import ProviderUnavailable, Worker

DONE_RESULT = {
    "status": "done",
    "summary": "Added hello.txt",
    "files_changed": ["hello.txt"],
    "next_steps": [],
    "knowledge_notes": "Created hello.txt as requested.",
}


@dataclass
class FakeProvider:
    """Scripted provider. Writes `write_file` into the worktree, emits two steps."""

    outcome: Outcome = Outcome.SUCCEEDED
    result: dict | None = field(default_factory=lambda: dict(DONE_RESULT))
    error: str | None = None
    write_file: str | None = "hello.txt"
    rate_limit: RateLimit | None = None
    wait_for_cancel: bool = False
    crash: bool = False
    complexity: int = 3
    requests: list[RunRequest] = field(default_factory=list)
    helper_requests: list[RunRequest] = field(default_factory=list)

    kind = "claude_code"

    async def run(self, req, on_step, should_cancel) -> RunResult:
        if req.result_schema is router.CLASSIFY_SCHEMA:
            self.helper_requests.append(req)
            score = {"status": "done", "complexity": self.complexity, "risk": "medium"}
            return RunResult(outcome=Outcome.SUCCEEDED, result={**score, "reason": "test"})
        self.requests.append(req)
        if self.crash:
            raise RuntimeError("boom")
        await on_step(Step(StepType.SYSTEM, input_excerpt="init"))
        if self.write_file:
            (Path(req.cwd) / self.write_file).write_text("hi\n", encoding="utf-8")
        await on_step(Step(StepType.TOOL_USE, tool_name="Write", input_excerpt="hello.txt"))
        if self.wait_for_cancel:
            for _ in range(200):
                if await should_cancel():
                    return RunResult(outcome=Outcome.CANCELLED, error="cancelled")
                await asyncio.sleep(0.05)
        return RunResult(
            outcome=self.outcome,
            error=self.error,
            result=self.result if self.outcome != Outcome.PROVIDER_ERROR else None,
            usage=Usage(input=100, output=50, cache_read=1000, cache_write=200),
            cost_usd=Decimal("0.0012"),
            num_turns=3,
            tool_calls=1,
            rate_limit=self.rate_limit,
        )


@pytest.fixture(autouse=True)
def worktree_root(monkeypatch, tmp_path) -> Path:
    root = tmp_path / "worktrees"
    monkeypatch.setattr(get_settings(), "worktree_root", str(root))
    return root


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
        "run": True,
        "complexity": 3,  # scored: no classifier call
        "risk": "medium",
    }
    r = await client.post("/api/tasks", json={**body, **kw})
    assert r.status_code == 201, r.text
    return r.json()["id"]


async def _tick(provider: FakeProvider) -> Worker:
    w = Worker(lambda: provider, get_sessionmaker())
    started = await w.tick()
    await asyncio.gather(*started)
    return w


async def _get(session, model, id_):
    session.expire_all()
    return await session.get(model, id_)


async def test_success_commits_to_task_branch_and_marks_done(
    client, session, project_id, dev_id, git_repo, worktree_root
):
    tid = await _task(client, project_id, dev_id, complexity=None, risk=None)
    provider = FakeProvider()
    await _tick(provider)

    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.DONE
    assert len(provider.helper_requests) == 1 and provider.helper_requests[0].tools == []
    assert task.branch == f"task/{tid}-add-hello"
    assert Path(task.worktree_path).parent.parent == worktree_root.resolve()
    assert task.model_chosen == "claude-sonnet-5-5"
    assert task.model_reason == "complexity 3, medium risk → rule 'normal'"
    assert (task.complexity, task.risk) == (3, "medium")

    helper = await session.scalar(select(Run).where(Run.task_id == tid, Run.kind == RunKind.HELPER))
    assert helper.status == RunStatus.SUCCEEDED and helper.model == "claude-haiku-5-5"
    run = await session.scalar(select(Run).where(Run.task_id == tid, Run.kind == RunKind.DEV))
    assert run.status == RunStatus.SUCCEEDED
    assert run.files_changed == ["hello.txt"]
    assert "+hi" in run.diff
    assert run.result["knowledge_notes"] == "Created hello.txt as requested."
    assert (run.input_tokens, run.output_tokens, run.cache_read_tokens) == (100, 50, 1000)
    assert run.cost_usd == Decimal("0.0012") and run.lease_until is None
    steps = (await session.scalars(select(RunStep.seq).where(RunStep.run_id == run.id))).all()
    assert sorted(steps) == [1, 2]

    # main is untouched; the work is a commit on the task branch
    main_log = await run_cmd(["git", "log", "--oneline", "main"], cwd=git_repo)
    assert len(main_log.out.splitlines()) == 1
    branch_log = await run_cmd(["git", "log", "--oneline", task.branch], cwd=git_repo)
    assert f"task #{tid}" in branch_log.out.splitlines()[0]

    req = provider.requests[0]
    assert req.system_prompt_mode == "replace"
    assert req.max_budget_usd == Decimal("2.00")
    assert f"Task #{tid}: Add hello" in req.prompt
    types = (await session.scalars(select(Event.type).where(Event.task_id == tid))).all()
    assert "run.started" in types and "run.finished" in types


async def test_dependent_is_promoted_and_runs_next(client, session, project_id, dev_id):
    a = await _task(client, project_id, dev_id, "A")
    b = await _task(client, project_id, dev_id, "B", depends_on=[a])
    await _tick(FakeProvider())
    assert (await _get(session, Task, b)).status == TaskStatus.READY
    await _tick(FakeProvider(write_file="b.txt"))
    assert (await _get(session, Task, b)).status == TaskStatus.DONE


async def test_rerun_reuses_worktree(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(outcome=Outcome.FAILED, error="agent reported 'failed'"))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.READY  # agent failure: automatic retry
    assert task.fail_count_by_model == {"claude-sonnet-5-5": 1}
    await _tick(FakeProvider(write_file="other.txt"))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.DONE
    runs = (await session.scalars(select(Run).where(Run.task_id == tid).order_by(Run.id))).all()
    assert [r.status for r in runs] == [RunStatus.FAILED, RunStatus.SUCCEEDED]
    assert set(runs[1].files_changed) == {"hello.txt", "other.txt"}  # first run's work kept


async def test_provider_error_retries_with_backoff_then_blocks(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(outcome=Outcome.PROVIDER_ERROR, error="network"))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.READY and task.provider_retries == 1
    assert task.retry_at > datetime.now(UTC) + timedelta(seconds=5)

    # waiting for retry_at: not picked up
    p = FakeProvider()
    await _tick(p)
    assert p.requests == []

    task.retry_at, task.provider_retries = None, 3
    await session.commit()
    await _tick(FakeProvider(outcome=Outcome.PROVIDER_ERROR, error="network"))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and "provider failed" in task.blocked_reason


async def test_provider_crash_is_treated_as_provider_error(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(crash=True))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.READY and task.provider_retries == 1


async def test_agent_blocked_and_limit_outcomes(client, session, project_id, dev_id):
    a = await _task(client, project_id, dev_id, "Needs decision")
    await _tick(FakeProvider(outcome=Outcome.AGENT_BLOCKED, error="which DB?"))
    t = await _get(session, Task, a)
    assert t.status == TaskStatus.BLOCKED and t.blocked_reason == "which DB?"

    b = await _task(client, project_id, dev_id, "Too long", model_override="claude-sonnet-5-5")
    await _tick(FakeProvider(outcome=Outcome.LIMIT, error="max turns reached", result=None))
    assert (await _get(session, Task, b)).status == TaskStatus.FAILED  # override: no retry


async def test_failures_escalate_model_then_block(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    models = []
    for _ in range(4):
        p = FakeProvider(outcome=Outcome.FAILED, error="agent reported 'failed'")
        await _tick(p)
        models.append(p.requests[0].model)
    assert models == ["claude-sonnet-5-5"] * 2 + ["claude-opus-5-5"] * 2
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and "no model left" in task.blocked_reason
    assert "escalated" in task.model_reason

    # "Run" again: a fresh attempt with the counters reset
    assert (await client.post(f"/api/tasks/{tid}/run")).status_code == 200
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.READY and task.fail_count_by_model == {}


async def test_opus_over_budget_waits_for_approval(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id, complexity=5, risk="high")
    session.add(
        Run(
            kind=RunKind.DEV,
            provider="claude_code",
            model="claude-opus-5-5",
            status=RunStatus.SUCCEEDED,
            input_tokens=2000,
        )
    )
    await set_setting(session, "budgets", {"daily_opus_token_budget": 1000})
    await set_setting(session, "approvals", {"cost_threshold_tokens": None})
    await session.commit()
    p = FakeProvider()
    await _tick(p)
    assert p.requests == []
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and "Opus" in task.blocked_reason
    ap = (await client.get("/api/approvals", params={"status": "pending"})).json()
    assert [a["kind"] for a in ap] == ["opus"]
    r = await client.post(f"/api/approvals/{ap[0]['id']}/decide", json={"approve": True})
    assert r.status_code == 200, r.text
    await _tick(p)
    assert p.requests[0].model == "claude-opus-5-5"


async def test_cost_threshold_waits_for_approval(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id, complexity=5, risk="medium")
    p = FakeProvider()
    await _tick(p)  # complexity 5 estimate (180k) > threshold (150k)
    task = await _get(session, Task, tid)
    assert p.requests == [] and task.status == TaskStatus.BLOCKED
    assert task.estimated_tokens == 180_000
    ap = (await client.get("/api/approvals")).json()
    assert ap[0]["kind"] == "cost" and ap[0]["payload"]["estimated_tokens"] == 180_000
    await client.post(f"/api/approvals/{ap[0]['id']}/decide", json={"approve": True})
    await _tick(p)
    assert len(p.requests) == 1


async def test_usage_threshold_pauses_until_reset_then_resumes(client, session, project_id, dev_id):
    reset = datetime.now(UTC) + timedelta(days=2)
    rl = RateLimit(status="allowed", five_hour_pct=20, seven_day_pct=86, seven_day_resets_at=reset)
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(rate_limit=rl))
    assert (await _get(session, Task, tid)).status == TaskStatus.DONE  # the run itself finished

    w = await get_setting(session, "workers")
    assert w["paused"] and "7-day usage 86% ≥ 85%" in w["paused_reason"]
    assert datetime.fromisoformat(w["paused_until"]) == reset
    account = await session.scalar(select(Account).where(Account.provider == "claude_code"))
    await session.refresh(account)
    assert account.meta["usage"]["seven_day_pct"] == 86

    # paused: nothing starts
    t2 = await _task(client, project_id, dev_id, "Next")
    p = FakeProvider()
    await _tick(p)
    assert p.requests == []

    # window over: auto-resume and run
    w["paused_until"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    await set_setting(session, "workers", w)
    await session.commit()
    await _tick(p)
    assert (await _get(session, Task, t2)).status == TaskStatus.DONE
    assert not (await get_setting(session, "workers"))["paused"]


async def test_five_hour_threshold_is_configurable(client, session, project_id, dev_id):
    await set_setting(
        session, "usage_limits", {"pause_at_five_hour_pct": 50, "pause_at_seven_day_pct": 85}
    )
    await session.commit()
    rl = RateLimit(status="allowed", five_hour_pct=55, seven_day_pct=10)
    await _task(client, project_id, dev_id)
    await _tick(FakeProvider(rate_limit=rl))
    w = await get_setting(session, "workers")
    assert w["paused"] and "5-hour" in w["paused_reason"]


async def test_auto_pause_never_overrides_manual_pause(client, session, project_id, dev_id):
    await _task(client, project_id, dev_id)
    started = Worker(lambda: FakeProvider(), get_sessionmaker())
    # pause manually while the run is in flight, then let it report high usage
    rl = RateLimit(status="allowed", seven_day_pct=99)
    provider = FakeProvider(rate_limit=rl, wait_for_cancel=False)
    started.provider_factory = lambda: provider
    tasks = await started.tick()
    await control.pause_workers(session, "my pause")
    await commit(session)
    await asyncio.gather(*tasks)
    w = await get_setting(session, "workers")
    assert w["paused_reason"] == "my pause" and w["paused_until"] is None


async def test_usage_limit_requeues_and_pauses(client, session, project_id, dev_id):
    reset = datetime.now(UTC) + timedelta(hours=3)
    rl = RateLimit(status="rejected", resets_at=reset)
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(outcome=Outcome.USAGE_LIMITED, error="usage limit", rate_limit=rl))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.READY and task.provider_retries == 0
    w = await get_setting(session, "workers")
    assert w["paused"] and datetime.fromisoformat(w["paused_until"]) == reset
    account = await session.scalar(select(Account).where(Account.provider == "claude_code"))
    await session.refresh(account)
    assert account.status == "limited"


async def test_daily_token_cap_pauses_until_midnight(client, session, project_id, dev_id):
    row = await get_setting(session, "budgets")
    await set_setting(session, "budgets", {**row, "daily_token_budget": 1000})
    session.add(
        Run(
            kind=RunKind.DEV,
            provider="claude_code",
            model="m",
            status=RunStatus.SUCCEEDED,
            input_tokens=600,
            output_tokens=500,
        )  # fmt: skip
    )
    await session.commit()
    await _task(client, project_id, dev_id)
    p = FakeProvider()
    await _tick(p)
    assert p.requests == []
    w = await get_setting(session, "workers")
    assert w["paused"] and "daily token cap reached (1,100/1,000)" in w["paused_reason"]
    until = datetime.fromisoformat(w["paused_until"]).astimezone()
    assert (until.hour, until.minute) == (0, 0)


async def test_task_cost_budget_blocks(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    session.add(
        Run(
            task_id=tid,
            project_id=project_id,
            kind=RunKind.DEV,
            provider="claude_code",
            model="m",
            status=RunStatus.FAILED,
            cost_usd=Decimal("2.50"),
        )  # fmt: skip
    )
    await session.commit()
    p = FakeProvider()
    await _tick(p)
    assert p.requests == []
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and "cost budget" in task.blocked_reason


@pytest.mark.parametrize(
    ("then", "expected"), [("block_task", "blocked"), ("cancel_task", "cancelled")]
)
async def test_cancel_running_run(client, session, project_id, dev_id, then, expected):
    tid = await _task(client, project_id, dev_id)
    w = Worker(lambda: FakeProvider(wait_for_cancel=True), get_sessionmaker())
    started = await w.tick()
    for _ in range(100):
        run_id = await session.scalar(select(Run.id).where(Run.task_id == tid))
        if run_id:
            break
        await asyncio.sleep(0.05)
    if then == "block_task":
        assert (await client.post(f"/api/runs/{run_id}/cancel")).json() == {"requested": True}
    else:
        assert (await client.post(f"/api/tasks/{tid}/cancel")).status_code == 200
    await asyncio.gather(*started)
    assert (await _get(session, Task, tid)).status == expected
    assert (await _get(session, Run, run_id)).status == RunStatus.CANCELLED


async def test_startup_recovers_interrupted_runs(client, session, project_id, dev_id):
    from app.core import tasks as core

    tid = await _task(client, project_id, dev_id)
    task = await session.get(Task, tid)
    core.change_status(session, task, TaskStatus.IN_PROGRESS, actor="test")
    session.add(
        Run(
            task_id=tid,
            project_id=project_id,
            kind=RunKind.DEV,
            provider="claude_code",
            model="m",
            status=RunStatus.RUNNING,
            lease_until=datetime.now(UTC) + timedelta(minutes=5),
        )  # fmt: skip
    )
    await session.commit()
    recovered = await Worker(lambda: FakeProvider(), get_sessionmaker()).startup()
    assert len(recovered) == 1
    assert (await _get(session, Task, tid)).status == TaskStatus.READY
    run = await session.scalar(select(Run).where(Run.task_id == tid))
    assert run.status == RunStatus.FAILED and "worker stopped" in run.error


async def test_paused_project_and_global_pause_are_skipped(client, session, project_id, dev_id):
    await _task(client, project_id, dev_id)
    await client.patch(f"/api/projects/{project_id}", json={"status": "paused"})
    p = FakeProvider()
    await _tick(p)
    assert p.requests == []

    await client.patch(f"/api/projects/{project_id}", json={"status": "active"})
    r = await client.post("/api/worker/pause", json={"reason": "lunch"})
    assert r.json()["paused"] is True and r.json()["paused_reason"] == "lunch"
    await _tick(p)
    assert p.requests == []
    await client.post("/api/worker/resume")
    await _tick(p)
    assert len(p.requests) == 1


async def test_missing_cli_pauses_for_a_while(client, session, project_id, dev_id):
    await _task(client, project_id, dev_id)

    def no_cli():
        raise ProviderUnavailable("Claude Code CLI not found")

    w = Worker(no_cli, get_sessionmaker())
    assert await w.tick() == []
    s = await get_setting(session, "workers")
    assert s["paused"] and "not found" in s["paused_reason"] and s["paused_until"]


async def test_worktree_under_a_folder_with_claude_md_is_refused(
    client, session, project_id, dev_id, monkeypatch, tmp_path
):
    """Claude Code loads CLAUDE.md from parent folders: never run agents under another project."""
    outer = tmp_path / "some-project"
    outer.mkdir()
    (outer / "CLAUDE.md").write_text("other project's rules\n", encoding="utf-8")
    monkeypatch.setattr(get_settings(), "worktree_root", str(outer / "worktrees"))
    tid = await _task(client, project_id, dev_id)
    p = FakeProvider()
    await _tick(p)
    assert p.requests == []
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and "CLAUDE.md" in task.blocked_reason


def test_default_worktree_root_is_outside_the_repo(monkeypatch):
    from app.config import REPO_ROOT, Settings

    monkeypatch.setenv("LOCALAPPDATA", "C:\\Users\\x\\AppData\\Local")
    s = Settings(worktree_root="")
    assert s.worktree_root_path() == Path("C:\\Users\\x\\AppData\\Local\\AgentPortal\\worktrees")
    assert REPO_ROOT not in s.worktree_root_path().parents
    assert Settings.model_fields["worktree_root"].default == ""


async def test_worker_status_and_run_detail_api(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider())
    st = (await client.get("/api/worker")).json()
    assert st["tokens_today"] == 1350 and st["daily_token_cap"] > 0
    assert st["running"] == [] and st["usage_limits"]["pause_at_seven_day_pct"] == 85
    runs = (await client.get(f"/api/tasks/{tid}/runs")).json()
    detail = (await client.get(f"/api/runs/{runs[0]['id']}")).json()
    assert [s["seq"] for s in detail["steps"]] == [1, 2] and "+hi" in detail["diff"]
    assert (await client.get("/api/runs/999")).status_code == 404
