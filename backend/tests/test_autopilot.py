"""Autopilot (the default): nothing asks me except a triage escalation and the round limit."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import approvals, autopilot
from app.core.settings_store import set_setting
from app.db.enums import PlanStatus, RunKind, RunStatus, TaskStatus
from app.db.models import Approval, Project, Run, Task
from tests.fakes import FakeProvider
from tests.test_goals import GoalProvider, _verdict, make_plan, reload, tick
from tests.test_worker import _get, _task, _tick

pytestmark = pytest.mark.autopilot


@pytest.fixture(autouse=True)
def worktree_root(monkeypatch, tmp_path) -> Path:
    root = tmp_path / "worktrees"
    monkeypatch.setattr(get_settings(), "worktree_root", str(root))
    return root


@pytest.fixture(autouse=True)
async def smoke_off(session):
    await set_setting(session, "smoke", {"enabled": False})
    await session.commit()


@pytest.fixture
async def project_id(client, git_repo: Path) -> int:
    r = await client.post("/api/projects", json={"name": "Shop", "repo_path": str(git_repo)})
    return r.json()["id"]


@pytest.fixture
async def dev_id(session) -> int:
    from app.db.models import Agent

    return await session.scalar(select(Agent.id).where(Agent.key == "backend_dev"))


async def _approvals(session) -> list[str]:
    session.expire_all()
    return list((await session.scalars(select(Approval.kind))).all())


async def test_new_projects_start_without_approvals_and_show_the_badge(
    client, session, git_repo, tmp_path
):
    r = await client.post("/api/projects", json={"name": "Shop", "repo_path": str(git_repo)})
    p = r.json()
    assert p["config"]["approvals"] == autopilot.NEW_PROJECT_APPROVALS
    assert p["autopilot"] is True
    assert p["effective_approvals"] == {
        "approve_plan": False,
        "approve_merge": False,
        "cost_threshold_tokens": None,
    }
    project = await session.get(Project, p["id"])
    assert not await approvals.gate_enabled(session, project, "approve_plan")
    assert not await approvals.gate_enabled(session, project, "approve_merge")
    assert await approvals.cost_threshold(session, project) is None

    # A gate I turn on for the project wins, and the badge goes away.
    cfg = {"approvals": {**p["config"]["approvals"], "approve_merge": True}}
    out = (await client.patch(f"/api/projects/{p['id']}", json={"config": cfg})).json()
    assert out["autopilot"] is False and out["effective_approvals"]["approve_merge"] is True

    # Autopilot off: new projects get the global gates again.
    await client.put("/api/settings/autopilot", json={"enabled": False})
    repo2 = tmp_path / "other"
    r = await client.post(
        "/api/projects", json={"name": "Two", "repo_path": str(repo2), "create_repo": True}
    )
    p2 = r.json()
    assert r.status_code == 201, r.text
    assert "approvals" not in p2["config"] and p2["autopilot"] is False
    assert p2["effective_approvals"]["approve_plan"] is True
    listed = {x["id"]: x["autopilot"] for x in (await client.get("/api/projects")).json()}
    assert listed == {p["id"]: False, p2["id"]: False}


async def test_projects_without_own_gates_follow_autopilot(client, session, project_id):
    project = await session.get(Project, project_id)
    project.config = {}
    await session.commit()
    assert (await client.get(f"/api/projects/{project_id}")).json()["autopilot"] is True


async def test_cto_question_does_not_ask_me_on_autopilot(client, session, project_id, dev_id):
    plan = await make_plan(session, project_id, dev_id)
    await tick(GoalProvider([_verdict("needs_human", question="Which payment provider?")]))
    plan = await reload(session, plan)
    assert plan.status == PlanStatus.COMPLETED
    assert plan.verification["autopilot"] == "Which payment provider?"
    assert await _approvals(session) == []


async def test_round_limit_still_asks_me(client, session, project_id, dev_id):
    plan = await make_plan(session, project_id, dev_id, rounds=2)
    follow = _verdict("follow_up", gaps=["no tests"], tasks=[])
    await tick(GoalProvider([follow]))
    plan = await reload(session, plan)
    assert plan.status == PlanStatus.NEEDS_INPUT and "2 follow-up rounds" in plan.error
    assert await _approvals(session) == ["blocked"]


async def test_triage_escalation_still_asks_me(client, session, project_id, dev_id):
    from app.core import triage

    task = Task(project_id=project_id, title="Pay", status=TaskStatus.BLOCKED)
    session.add(task)
    await session.flush()
    await triage._escalate(session, task, "Which payment provider?", run_id=None)
    await session.commit()
    assert await _approvals(session) == ["blocked"]


async def test_opus_over_budget_drops_to_sonnet_without_asking(client, session, project_id, dev_id):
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
    await session.commit()
    p = FakeProvider()
    await _tick(p)
    assert p.requests[0].model == "claude-sonnet-5-5"
    assert "Opus daily budget reached → Sonnet" in (await _get(session, Task, tid)).model_reason
    assert await _approvals(session) == []


async def test_big_task_runs_without_cost_approval(client, session, project_id, dev_id):
    await _task(client, project_id, dev_id, complexity=5, risk="medium")  # 180k estimate
    p = FakeProvider()
    await _tick(p)
    task = (await session.scalars(select(Task))).first()
    assert len(p.requests) == 1, (task.status, task.blocked_reason) and await _approvals(
        session
    ) == []


async def test_autopilot_setting_is_validated(client):
    r = await client.put("/api/settings/autopilot", json={"enabled": "yes"})
    assert r.status_code == 422
