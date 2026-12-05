"""Goal loop: all tasks of a plan closed -> CTO verifies -> complete / follow-ups / me."""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import demos, goals
from app.core.events import commit
from app.core.providers.base import Outcome, RunRequest, RunResult, Usage
from app.core.settings_store import get_setting, set_setting
from app.db.enums import PlanStatus, RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Approval, Event, Plan, Project, Run, Task
from app.db.session import get_sessionmaker
from app.worker.engine import Worker

DIFF = "--- a/api.py\n+++ b/api.py\n@@\n+def items():\n+    return []\n-old\n"


def _verdict(verdict="complete", **over) -> dict:
    return {"status": "done", "verdict": verdict, "summary": "ok", "gaps": [], **over}


def _task(key="f1", **over) -> dict:
    return {
        "key": key,
        "title": "Add pagination",
        "description": "page param",
        "acceptance_criteria": ["GET /items?page=2 works"],
        "agent": "backend_dev",
        "depends_on": [],
        "complexity": 2,
        "risk": "low",
        "reason": "small",
        **over,
    }


@dataclass
class GoalProvider:
    verdicts: list[dict] = field(default_factory=lambda: [_verdict()])
    outcome: Outcome = Outcome.SUCCEEDED
    requests: list[RunRequest] = field(default_factory=list)
    demo_requests: list[RunRequest] = field(default_factory=list)
    kind = "claude_code"

    async def run(self, req, on_step, should_cancel) -> RunResult:
        if req.result_schema is demos.SUMMARY_SCHEMA:  # the demo of a completed goal
            self.demo_requests.append(req)
            return RunResult(
                outcome=Outcome.SUCCEEDED, result={"status": "done", "summary": "დემო"}
            )
        self.requests.append(req)
        ok = self.outcome == Outcome.SUCCEEDED
        return RunResult(
            outcome=self.outcome,
            result=self.verdicts.pop(0) if ok else None,
            error=None if ok else "boom",
            usage=Usage(input=400, output=100),
        )


@pytest.fixture(autouse=True)
def worktree_root(monkeypatch, tmp_path) -> Path:
    root = tmp_path / "worktrees"
    monkeypatch.setattr(get_settings(), "worktree_root", str(root))
    return root


@pytest.fixture(autouse=True)
async def smoke_off(session):
    """Goal tests run without the smoke step; the smoke tests below switch it on."""
    cfg = await get_setting(session, "smoke")
    await set_setting(session, "smoke", {**cfg, "enabled": False})
    await commit(session)


@pytest.fixture
async def project_id(client, git_repo: Path) -> int:
    r = await client.post("/api/projects", json={"name": "Shop", "repo_path": str(git_repo)})
    return r.json()["id"]


@pytest.fixture
async def dev_id(session) -> int:
    return await session.scalar(select(Agent.id).where(Agent.key == "backend_dev"))


async def make_plan(
    session,
    project_id,
    dev_id,
    *,
    statuses=(TaskStatus.DONE,),
    rounds=0,
    status=PlanStatus.APPROVED,
) -> Plan:
    plan = Plan(project_id=project_id, goal="Sell items", status=status, plan={}, rounds=rounds)
    session.add(plan)
    await session.flush()
    for n, st in enumerate(statuses, 1):
        t = Task(
            project_id=project_id,
            plan_id=plan.id,
            title=f"Items API {n}",
            assigned_agent_id=dev_id,
            status=st,
        )
        session.add(t)
        await session.flush()
        if st == TaskStatus.DONE:
            session.add(
                Run(
                    task_id=t.id,
                    project_id=project_id,
                    agent_id=dev_id,
                    kind=RunKind.DEV,
                    provider="claude_code",
                    model="claude-sonnet-5-5",
                    status=RunStatus.SUCCEEDED,
                    result={"summary": "Built the items endpoint", "knowledge_notes": "GET /items"},
                    files_changed=["api.py"],
                    diff=DIFF,
                )
            )
    await commit(session)
    await session.refresh(plan)
    return plan


async def tick(provider) -> None:
    w = Worker(lambda: provider, get_sessionmaker())
    await asyncio.gather(*await w.tick())


async def reload(session, plan: Plan) -> Plan:
    plan_id = plan.id if isinstance(plan, Plan) else plan
    session.expire_all()
    return await session.get(Plan, plan_id)


async def test_complete_verdict_completes_the_goal(client, session, project_id, dev_id):
    plan = await make_plan(session, project_id, dev_id)
    provider = GoalProvider()
    await tick(provider)

    req = provider.requests[0]
    assert req.tools == [] and req.result_schema is goals.VERIFY_SCHEMA
    assert req.model == "claude-sonnet-5-5"
    assert "Goal:\nSell items" in req.prompt
    assert "Built the items endpoint" in req.prompt and "+2/-1" in req.prompt
    assert "api.py" in req.prompt and "def items" not in req.prompt  # summaries, not code
    plan = await reload(session, plan)
    assert plan.status == PlanStatus.COMPLETED and plan.verification["verdict"] == "complete"
    run = await session.scalar(select(Run).where(Run.kind == RunKind.VERIFY))
    assert run.status == RunStatus.SUCCEEDED and run.project_id == project_id
    assert (run.input_tokens, run.output_tokens) == (400, 100) and run.task_id is None
    types = (await session.scalars(select(Event.type).order_by(Event.id))).all()
    assert "goal.verifying" in types and "goal.completed" in types


async def test_open_tasks_or_nothing_built_are_not_verified(client, session, project_id, dev_id):
    open_plan = await make_plan(
        session, project_id, dev_id, statuses=(TaskStatus.DONE, TaskStatus.BACKLOG)
    )
    cancelled = await make_plan(session, project_id, dev_id, statuses=(TaskStatus.CANCELLED,))
    open_id, cancelled_id = open_plan.id, cancelled.id
    provider = GoalProvider()
    await tick(provider)
    assert provider.requests == []
    assert (await reload(session, open_id)).status == PlanStatus.APPROVED
    assert (await reload(session, cancelled_id)).status == PlanStatus.APPROVED


async def test_follow_up_creates_scheduled_tasks_in_the_same_plan(
    client, session, project_id, dev_id
):
    plan = await make_plan(session, project_id, dev_id)
    verdict = _verdict("follow_up", gaps=["no pagination"], tasks=[_task()])
    await tick(GoalProvider([verdict]))

    plan = await reload(session, plan)
    assert plan.status == PlanStatus.APPROVED and plan.rounds == 1
    new = await session.scalar(select(Task).where(Task.title == "Add pagination"))
    assert new.plan_id == plan.id and new.scheduled and new.status == TaskStatus.READY
    assert new.created_by == "cto"
    assert plan.verification["gaps"] == ["no pagination"]
    ev = await session.scalar(select(Event).where(Event.type == "goal.follow_up"))
    assert ev.data["task_ids"] == [new.id] and "no pagination" in ev.message

    # when the follow-up is done too, the goal is checked again and told what was followed up
    new.status = TaskStatus.DONE
    await commit(session)
    provider = GoalProvider()
    await tick(provider)
    assert "no pagination" in provider.requests[0].prompt
    assert "check 2" in provider.requests[0].prompt
    assert (await reload(session, plan)).status == PlanStatus.COMPLETED


async def test_round_limit_asks_me_then_my_answer_decides(client, session, project_id, dev_id):
    plan = await make_plan(session, project_id, dev_id, rounds=2)
    verdict = _verdict("follow_up", gaps=["still no auth"], tasks=[_task()])
    await tick(GoalProvider([verdict]))

    plan = await reload(session, plan)
    assert plan.status == PlanStatus.NEEDS_INPUT and "2 follow-up rounds" in plan.error
    assert await session.scalar(select(Task).where(Task.title == "Add pagination")) is None
    ap = await session.scalar(select(Approval).where(Approval.plan_id == plan.id))
    assert ap.kind == "blocked" and "still no auth" in ap.payload["message"]

    r = await client.post(
        f"/api/approvals/{ap.id}/decide", json={"approve": False, "note": "auth is out of scope"}
    )
    assert r.status_code == 200, r.text
    plan = await reload(session, plan)
    assert plan.status == PlanStatus.VERIFYING and plan.rounds == 1
    assert plan.verification["note"] == "auth is out of scope"
    provider = GoalProvider()
    await tick(provider)
    assert "auth is out of scope" in provider.requests[0].prompt
    assert (await reload(session, plan)).status == PlanStatus.COMPLETED


async def test_approving_a_needs_input_plan_accepts_the_goal(client, session, project_id, dev_id):
    plan = await make_plan(session, project_id, dev_id)
    await tick(GoalProvider([_verdict("needs_human", question="Which payment provider?")]))
    plan = await reload(session, plan)
    assert plan.status == PlanStatus.NEEDS_INPUT and plan.error == "Which payment provider?"
    ap = await session.scalar(select(Approval).where(Approval.plan_id == plan.id))
    assert (
        await client.post(f"/api/approvals/{ap.id}/decide", json={"approve": True})
    ).status_code == 200
    assert (await reload(session, plan)).status == PlanStatus.COMPLETED


async def test_invalid_follow_up_tasks_ask_me(client, session, project_id, dev_id):
    plan = await make_plan(session, project_id, dev_id)
    bad = _task(agent="nobody")
    await tick(GoalProvider([_verdict("follow_up", tasks=[bad])]))
    plan = await reload(session, plan)
    assert plan.status == PlanStatus.NEEDS_INPUT and "invalid follow-up" in plan.error


async def test_failed_check_is_retried_once_then_asks_me(client, session, project_id, dev_id):
    plan = await make_plan(session, project_id, dev_id)
    await tick(GoalProvider(outcome=Outcome.PROVIDER_ERROR))
    plan = await reload(session, plan)
    assert plan.status == PlanStatus.VERIFYING and plan.verification["attempts"] == 1
    await tick(GoalProvider(outcome=Outcome.PROVIDER_ERROR))
    plan = await reload(session, plan)
    assert plan.status == PlanStatus.NEEDS_INPUT and "verification failed" in plan.error
    runs = (await session.scalars(select(Run).where(Run.kind == RunKind.VERIFY))).all()
    assert [r.status for r in runs] == [RunStatus.FAILED, RunStatus.FAILED]


async def test_verification_can_be_switched_off(client, session, project_id, dev_id):
    cfg = await get_setting(session, "goals")
    await set_setting(session, "goals", {**cfg, "verify": False})
    await commit(session)
    plan = await make_plan(session, project_id, dev_id)
    provider = GoalProvider()
    await tick(provider)
    assert provider.requests == []
    assert (await reload(session, plan)).status == PlanStatus.COMPLETED


async def test_goals_setting_is_validated(client):
    ok = {"verify": True, "max_goal_rounds": 1, "max_follow_up_tasks": 4}
    assert (await client.put("/api/settings/goals", json=ok)).status_code == 200
    bad = {**ok, "max_goal_rounds": -1}
    assert (await client.put("/api/settings/goals", json=bad)).status_code == 422


def test_diff_size_ignores_file_headers():
    assert goals.diff_size(DIFF) == (2, 1)
    assert goals.diff_size(None) == (0, 0)


# --- smoke check before the CTO looks ---------------------------------------------------------

DEAD_APP = {
    "name": "backend",
    "cmd": ["python", "-c", "import sys; print('bad config'); sys.exit(3)"],
}
WEB_APP = {
    "name": "web",
    "kind": "frontend",
    "cmd": "python -m http.server {port} --bind 127.0.0.1",
    "probes": ["/"],
}


async def enable_smoke(session, project_id, apps=None, **cfg_over):
    cfg = await get_setting(session, "smoke")
    await set_setting(session, "smoke", {**cfg, "enabled": True})
    goals_cfg = await get_setting(session, "goals")
    await set_setting(session, "goals", {**goals_cfg, **cfg_over})
    project = await session.get(Project, project_id)
    project.config = {"smoke": {"apps": apps}} if apps else {}
    await commit(session)


async def test_failed_smoke_creates_fix_tasks_then_the_cto_sees_the_report(
    client, session, project_id, dev_id
):
    await enable_smoke(session, project_id, [DEAD_APP], max_goal_rounds=1)
    plan = await make_plan(session, project_id, dev_id)
    plan_id = plan.id
    provider = GoalProvider()
    await tick(provider)  # all closed -> smoke -> fails -> fix task (round 1)

    plan = await reload(session, plan_id)
    assert plan.status == PlanStatus.APPROVED and plan.rounds == 1
    fix = await session.scalar(select(Task).where(Task.title.like("Fix smoke check%")))
    assert fix.created_by == "qa" and fix.plan_id == plan_id and fix.scheduled
    assert fix.labels == ["smoke-fix"] and "exited with code 3" in fix.description
    assert "bad config" in fix.description
    assert provider.requests == []  # the CTO is not asked while fixes are pending
    types = (await session.scalars(select(Event.type).order_by(Event.id))).all()
    assert types.index("goal.smoke_started") < types.index("goal.smoke_failed")

    fix.status = TaskStatus.DONE
    await commit(session)
    await tick(provider)  # smoke fails again; no rounds left -> the CTO decides
    plan = await reload(session, plan_id)
    assert plan.status == PlanStatus.VERIFYING and "did not start" in plan.verification["smoke"]
    await tick(provider)
    assert "Smoke check of the running app:" in provider.requests[0].prompt
    assert "backend: did not start" in provider.requests[0].prompt
    assert (await reload(session, plan_id)).status == PlanStatus.COMPLETED


async def test_passing_smoke_goes_on_to_the_cto(client, session, project_id, dev_id):
    await enable_smoke(session, project_id, [WEB_APP])
    plan = await make_plan(session, project_id, dev_id)
    plan_id = plan.id
    provider = GoalProvider()
    await tick(provider)
    plan = await reload(session, plan_id)
    assert plan.status == PlanStatus.VERIFYING and plan.rounds == 0
    assert plan.verification["smoke"] == "web: ok (1 probes)"
    await tick(provider)
    assert "web: ok (1 probes)" in provider.requests[0].prompt
    assert (await reload(session, plan_id)).status == PlanStatus.COMPLETED


async def test_no_app_to_run_skips_smoke_quietly(client, session, project_id, dev_id):
    await enable_smoke(session, project_id)  # the test repo only has a README
    plan = await make_plan(session, project_id, dev_id)
    plan_id = plan.id
    provider = GoalProvider()
    await tick(provider)
    plan = await reload(session, plan_id)
    assert plan.status == PlanStatus.VERIFYING and plan.verification["smoke"] is None
    ev = await session.scalar(select(Event).where(Event.type == "goal.smoke_skipped"))
    assert "no app detected" in ev.message
    await tick(provider)
    assert "Smoke check" not in provider.requests[0].prompt


async def test_project_can_turn_smoke_off(client, session, project_id, dev_id):
    await enable_smoke(session, project_id)
    project = await session.get(Project, project_id)
    project.config = {"smoke": {"enabled": False}}
    await commit(session)
    plan = await make_plan(session, project_id, dev_id)
    plan_id = plan.id
    provider = GoalProvider()
    await tick(provider)  # straight to the CTO
    assert len(provider.requests) == 1
    assert (await reload(session, plan_id)).status == PlanStatus.COMPLETED
