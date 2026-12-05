import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import control, dev_tools, envs
from app.core.events import commit
from app.core.proc import run_cmd
from app.core.providers.base import Outcome, RateLimit
from app.core.settings_store import get_setting, set_setting
from app.db.enums import RunKind, RunStatus, TaskStatus
from app.db.models import Account, Agent, Event, Run, RunStep, Task
from app.db.session import get_sessionmaker
from app.worker.engine import ProviderUnavailable, Worker
from tests.fakes import DONE_RESULT, FakeProvider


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


async def test_success_commits_to_task_branch_then_checks(
    client, session, project_id, dev_id, git_repo, worktree_root
):
    tid = await _task(client, project_id, dev_id, complexity=None, risk=None)
    provider = FakeProvider()
    await _tick(provider)

    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.CHECKS  # developer done; the pipeline continues
    assert len(provider.helper_requests) == 1 and provider.helper_requests[0].tools == []
    assert provider.helper_requests[0].max_output_tokens == 2000  # Haiku helper limit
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


async def test_developer_gets_allowlisted_commands_in_the_project_env(
    client, session, project_id, dev_id, monkeypatch, tmp_path
):
    seen = {}

    async def fake_prepare(env_root, slug, worktree, tools):
        seen.update(slug=slug, worktree=worktree)
        return envs.Env(root=env_root / slug, vars={"PATH": "venv-bin", "VIRTUAL_ENV": "v"})

    monkeypatch.setattr(envs, "prepare", fake_prepare)
    tid = await _task(client, project_id, dev_id)
    provider = FakeProvider()
    await _tick(provider)

    req = provider.requests[0]
    assert "Bash" in req.tools and "Bash" not in req.allowed_tools
    assert "Bash(portal-test *)" in req.allowed_tools and "Read" in req.allowed_tools
    assert not [r for r in req.allowed_tools if "pip" in r or "ruff" in r or "pytest" in r]
    assert req.disallowed_tools == list(dev_tools.DENY_RULES)
    bin_dir, rest = req.env["PATH"].split(os.pathsep, 1)
    assert rest == "venv-bin" and (Path(bin_dir) / "portal-test").is_file()
    assert req.env["VIRTUAL_ENV"] == "v"
    assert "Shell: you may run only these commands: portal-test," in req.prompt
    assert "Repo map (" in req.prompt and "never cat whole projects" in req.prompt
    assert seen["slug"] == "shop" and Path(seen["worktree"]).name == f"task-{tid}"
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.CHECKS


async def test_env_error_runs_without_commands(client, session, project_id, dev_id, monkeypatch):
    async def broken(*a, **kw):
        raise envs.EnvError("pip install failed: no such package")

    monkeypatch.setattr(envs, "prepare", broken)
    tid = await _task(client, project_id, dev_id)
    provider = FakeProvider()
    await _tick(provider)

    req = provider.requests[0]
    assert "Bash" not in req.tools
    assert not any(t.startswith("Bash") for t in req.allowed_tools)
    assert "Shell commands are unavailable in this run" in req.prompt
    ev = await session.scalar(select(Event).where(Event.task_id == tid, Event.type == "env.error"))
    assert ev is not None and "no such package" in ev.message
    assert (await _get(session, Task, tid)).status == TaskStatus.CHECKS


async def test_commands_off_keeps_agent_tools(client, session, project_id, dev_id):
    cfg = await get_setting(session, "dev_commands")
    await set_setting(session, "dev_commands", {**cfg, "enabled": False})
    await commit(session)
    await _task(client, project_id, dev_id)
    provider = FakeProvider()
    await _tick(provider)
    req = provider.requests[0]
    assert "Bash" not in req.tools and req.allowed_tools == req.tools
    assert req.env == {} and "Shell:" not in req.prompt


async def test_dependent_waits_for_merge(client, session, project_id, dev_id):
    a = await _task(client, project_id, dev_id, "A")
    b = await _task(client, project_id, dev_id, "B", depends_on=[a])
    await _tick(FakeProvider())
    assert (await _get(session, Task, a)).status == TaskStatus.CHECKS
    # merge first: B waits until A is merged (done), not just coded
    assert (await _get(session, Task, b)).status == TaskStatus.BACKLOG


async def test_rerun_reuses_worktree(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(outcome=Outcome.FAILED, error="agent reported 'failed'"))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.READY  # agent failure: automatic retry
    assert not task.fail_count_by_model  # an agent failure never escalates
    await _tick(FakeProvider(write_file="other.txt"))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.CHECKS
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
    assert t.needs_triage and t.triage_count == 0  # a real failure: the CTO looks at it once
    cfg = await get_setting(session, "goals")
    await set_setting(session, "goals", {**cfg, "triage": False})  # keep the slot for task b
    await commit(session)

    b = await _task(client, project_id, dev_id, "Too long", model_override="claude-sonnet-5-5")
    await _tick(FakeProvider(outcome=Outcome.LIMIT, error="max turns reached", result=None))
    assert (await _get(session, Task, b)).status == TaskStatus.FAILED  # override: no retry


async def test_agent_failures_retry_on_the_same_model_never_escalate(
    client, session, project_id, dev_id
):
    tid = await _task(client, project_id, dev_id)
    models = []
    for _ in range(3):
        p = FakeProvider(outcome=Outcome.FAILED, error="agent reported 'failed'")
        await _tick(p)
        models.append(p.requests[0].model)
    assert models == ["claude-sonnet-5-5"] * 3
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.READY and not task.fail_count_by_model
    await _tick(FakeProvider())  # the run cap: triage, not Opus
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and task.needs_triage


async def test_out_of_rounds_goes_to_triage(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(outcome=Outcome.LIMIT, error="max turns reached", result=None))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and task.needs_triage
    assert task.blocked_reason.startswith("ran out of room") and not task.fail_count_by_model


async def test_refused_command_goes_to_triage_without_retry(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    p = FakeProvider(
        outcome=Outcome.FAILED,
        error="agent reported 'partial': could not start uvicorn",
        denials=["Bash: uvicorn app.main:app"],
    )
    await _tick(p)
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and task.needs_triage
    assert "may not use (Bash: uvicorn app.main:app)" in task.blocked_reason
    assert not task.fail_count_by_model  # no retry, no model escalation


async def test_missing_tool_cause_goes_to_triage(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    result = {**DONE_RESULT, "status": "partial", "cause": "missing_tool"}
    await _tick(
        FakeProvider(outcome=Outcome.FAILED, error="agent reported 'partial'", result=result)
    )
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and "missing tool" in task.blocked_reason


async def test_nothing_to_fix_counts_as_success(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    result = {**DONE_RESULT, "status": "partial", "files_changed": [], "cause": "nothing_to_fix"}
    p = FakeProvider(outcome=Outcome.FAILED, error="agent reported 'partial'", result=result,
                     write_file=None)  # fmt: skip
    await _tick(p)
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.DONE and not task.fail_count_by_model
    run = await session.scalar(select(Run).where(Run.task_id == tid))
    assert run.status == RunStatus.SUCCEEDED and run.error is None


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
    assert (await _get(session, Task, tid)).status == TaskStatus.CHECKS  # the run finished

    w = await get_setting(session, "workers")
    assert w["paused"] and "7-day usage 86% ≥ 85%" in w["paused_reason"]
    assert datetime.fromisoformat(w["paused_until"]) == reset
    account = await session.scalar(select(Account).where(Account.provider == "claude_code"))
    await session.refresh(account)
    assert account.meta["usage"]["seven_day_pct"] == 86
    from app.db.models import UsageSnapshot

    snap = await session.scalar(select(UsageSnapshot))
    assert snap.seven_day_pct == 86 and snap.run_id is not None and snap.source == "run"

    # paused: nothing starts
    t2 = await _task(client, project_id, dev_id, "Next")
    p = FakeProvider()
    await _tick(p)
    assert p.requests == []

    # window over: auto-resume and run (first task out of the way: it would go first)
    assert (await client.post(f"/api/tasks/{tid}/cancel")).json()["status"] == "cancelled"
    w = await get_setting(session, "workers")
    w["paused_until"] = (datetime.now(UTC) - timedelta(seconds=1)).isoformat()
    await set_setting(session, "workers", w)
    await session.commit()
    await _tick(p)
    assert (await _get(session, Task, t2)).status == TaskStatus.CHECKS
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


async def test_pause_is_logged_once_with_reason(client, session, caplog, monkeypatch):
    import logging

    # alembic's fileConfig (test schema setup) disables loggers that existed before it ran
    monkeypatch.setattr(logging.getLogger("worker"), "disabled", False)
    caplog.set_level(logging.INFO, logger="worker")
    await client.post("/api/worker/pause", json={"reason": "Claude 7-day usage 88%"})
    w = Worker(lambda: FakeProvider(), get_sessionmaker())
    for _ in range(3):
        await w.tick()
    paused = [r for r in caplog.records if "worker paused" in r.getMessage()]
    assert len(paused) == 1 and "Claude 7-day usage 88%" in paused[0].getMessage()
    await client.post("/api/worker/resume")
    await w.tick()
    assert any(r.getMessage() == "worker resumed" for r in caplog.records)


@pytest.mark.parametrize(
    ("result", "reason"),
    [
        (
            {**DONE_RESULT, "status": "partial", "summary": "wrote half"},
            "partial result: wrote half",
        ),
        ({**DONE_RESULT, "status": "failed", "summary": "I had no internet access"}, "no internet"),
        ({**DONE_RESULT, "status": "failed", "summary": "pydub is not installed"}, "not installed"),
        (
            {**DONE_RESULT, "status": "failed", "summary": "I'm not allowed to install it"},
            "install",
        ),
    ],
)
async def test_partial_or_cannot_goes_to_triage(
    client, session, project_id, dev_id, result, reason
):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(outcome=Outcome.FAILED, error="agent reported", result=result))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and task.needs_triage
    assert reason in task.blocked_reason and not task.fail_count_by_model


async def test_task_token_budget_blocks_for_triage(client, session, project_id, dev_id):
    pipe = await get_setting(session, "pipeline")
    await set_setting(session, "pipeline", {**pipe, "task_token_budget": {"3": 5000}})
    await commit(session)
    tid = await _task(client, project_id, dev_id, complexity=3, risk="low")
    p = FakeProvider(outcome=Outcome.FAILED, error="agent reported 'failed'")
    await _tick(p)
    assert p.requests[0].max_tokens == 5000  # nothing spent yet: the whole budget
    # Cache reads count 10%. The first run (in 100, out 50, write 200, read 1000) is 450
    # effective tokens; 40k more cache reads add 4000: 550 left for the next run.
    session.add(Run(task_id=tid, kind=RunKind.DEV, provider="claude_code", model="m",
                    status=RunStatus.FAILED, cache_read_tokens=40_000))  # fmt: skip
    await session.commit()
    p = FakeProvider(outcome=Outcome.FAILED, error="agent reported 'failed'")
    await _tick(p)
    assert p.requests[0].max_tokens == 550
    session.add(Run(task_id=tid, kind=RunKind.REVIEW, provider="claude_code", model="m",
                    status=RunStatus.SUCCEEDED, cache_read_tokens=1000))  # fmt: skip
    await session.commit()
    p = FakeProvider()
    await _tick(p)
    assert p.requests == []  # 450 + 4000 + 450 + 100 = 5000: budget used, no new run
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and task.needs_triage
    assert task.blocked_reason == "token budget reached: 5k of 5k effective tokens"


async def test_budget_stop_mid_run_goes_to_triage(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(outcome=Outcome.BUDGET, error="stopped after 120k tokens"))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and task.needs_triage
    assert task.blocked_reason.startswith("token budget reached") and not task.fail_count_by_model


async def test_max_three_developer_runs_then_triage(client, session, project_id, dev_id):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(outcome=Outcome.PROVIDER_ERROR, error="network"))
    task = await _get(session, Task, tid)
    assert task.dev_runs == 0  # a provider error is not the agent's attempt
    task.retry_at = None
    await session.commit()
    for _ in range(3):
        await _tick(FakeProvider(outcome=Outcome.TIMEOUT, error="timed out", result=None))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.READY and task.dev_runs == 3
    p = FakeProvider()
    await _tick(p)
    assert p.requests == []
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.BLOCKED and task.needs_triage
    assert task.blocked_reason == "3 developer runs used (max 3 per task)"
    # "Run" by me: a fresh attempt with its runs again
    assert (await client.post(f"/api/tasks/{tid}/run")).status_code == 200
    assert (await _get(session, Task, tid)).dev_runs == 0


async def test_stopped_run_keeps_its_work_and_tells_the_next_run(
    client, session, project_id, dev_id
):
    tid = await _task(client, project_id, dev_id)
    await _tick(FakeProvider(outcome=Outcome.TIMEOUT, error="timed out after 900s", result=None))
    task = await _get(session, Task, tid)
    assert task.status == TaskStatus.READY and task.feedback_kind == "stopped"
    assert "hello.txt" in task.feedback and "timed out after 900s" in task.feedback
    run = await session.scalar(select(Run).where(Run.task_id == tid))
    assert run.files_changed == ["hello.txt"] and "+hi" in run.diff  # committed on the branch
    log = await run_cmd(
        ["git", "log", "--format=%s", "-1", task.branch], cwd=Path(task.worktree_path)
    )
    assert "work in progress (stopped: timeout)" in log.out

    p = FakeProvider(write_file=None)
    await _tick(p)
    assert "stopped before it finished" in p.requests[0].prompt
    assert (await _get(session, Task, tid)).status == TaskStatus.CHECKS  # the kept work goes on
