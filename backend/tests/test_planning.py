"""CTO planning: plan validation, the planning run, approval -> tasks (spec 5)."""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import planning
from app.core.providers.base import Outcome, RunRequest, RunResult, Usage
from app.core.settings_store import set_setting
from app.db.enums import PlanStatus, RunKind, TaskStatus
from app.db.models import Milestone, Plan, Run, Task
from app.db.session import get_sessionmaker
from app.worker.engine import Worker

AGENTS = {"backend_dev", "frontend_dev", "qa"}


def _plan(**over) -> dict:
    plan = {
        "status": "planned",
        "summary": "API then UI",
        "milestones": [{"key": "m1", "title": "MVP"}],
        "tasks": [
            {
                "key": "t1",
                "title": "Add items API",
                "description": "CRUD for items",
                "acceptance_criteria": ["GET /items works"],
                "agent": "backend_dev",
                "milestone": "m1",
                "depends_on": [],
                "priority": 2,
                "complexity": 2,
                "risk": "low",
                "reason": "simple CRUD",
                "labels": [],
            },
            {
                "key": "t2",
                "title": "Items page",
                "description": "List items",
                "acceptance_criteria": ["page lists items"],
                "agent": "frontend_dev",
                "milestone": "m1",
                "depends_on": ["t1"],
                "complexity": 3,
                "risk": "medium",
                "reason": "new page",
            },
        ],
    }
    return {**plan, **over}


def test_validate_reports_problems():
    assert planning.validate(_plan(), AGENTS) == []
    bad = _plan()
    bad["tasks"][0]["agent"] = "reviewer"
    bad["tasks"][0]["depends_on"] = ["t2"]  # cycle t1 <-> t2
    bad["tasks"][1]["milestone"] = "nope"
    bad["tasks"].append({**bad["tasks"][1], "key": "t3", "depends_on": ["zz"]})
    problems = " | ".join(planning.validate(bad, AGENTS))
    assert "agent 'reviewer' is not available" in problems
    assert "dependency cycle" in problems
    assert "unknown milestone 'nope'" in problems
    assert "unknown dependency 'zz'" in problems
    dup = _plan()
    dup["tasks"][1]["key"] = "t1"
    assert "task keys are not unique" in planning.validate(dup, AGENTS)
    assert planning.validate({"tasks": []}, AGENTS) == ["the plan has no tasks"]


def _check_task(key: str, title: str, deps: list[str]) -> dict:
    return {**_plan()["tasks"][0], "key": key, "title": title, "depends_on": deps}


def test_check_only_tasks_are_dropped_and_dependents_relinked():
    plan = _plan()
    plan["tasks"] += [
        _check_task("t3", "Run the pytest suite and fix failures", ["t2"]),
        _check_task("t4", "Live smoke test with real edge-tts and the UI", ["t3"]),
        _check_task("t5", "Add docs page", ["t4", "t1"]),
    ]
    assert any("only runs tests" in p for p in planning.validate(plan, AGENTS))
    dropped = planning.drop_check_only(plan)
    assert dropped == [
        "Run the pytest suite and fix failures",
        "Live smoke test with real edge-tts and the UI",
    ]
    assert [t["key"] for t in plan["tasks"]] == ["t1", "t2", "t5"]
    assert plan["tasks"][2]["depends_on"] == ["t2", "t1"]  # t4 -> t3 -> t2
    assert planning.validate(plan, AGENTS) == []
    assert planning.is_check_only({"title": "API smoke test: start the server, check voices"})
    for title in ("Check password strength on signup", "Add smoke tests for the API",
                  "Write API smoke tests",
                  "Write pytest suite with mocked edge-tts", "Run migrations on startup"):  # fmt: skip
        assert not planning.is_check_only({"title": title}), title
    data = planning.follow_up_data([_check_task("f1", "Verify all tests pass", [])], 6)
    assert data["tasks"] == [] and data["dropped"] == ["Verify all tests pass"]


def test_repo_tree_skips_junk(tmp_path: Path):
    (tmp_path / "src" / "app").mkdir(parents=True)
    (tmp_path / "src" / "app" / "deep.py").write_text("")
    (tmp_path / "node_modules" / "x").mkdir(parents=True)
    (tmp_path / ".git").mkdir()
    (tmp_path / "README.md").write_text("")
    tree = planning.repo_tree(tmp_path)
    assert tree.splitlines() == ["src/", "  app/", "README.md"]


@dataclass
class PlanProvider:
    plans: list[dict] = field(default_factory=lambda: [_plan()])
    outcome: Outcome = Outcome.SUCCEEDED
    requests: list[RunRequest] = field(default_factory=list)
    kind = "claude_code"

    async def run(self, req, on_step, should_cancel) -> RunResult:
        self.requests.append(req)
        assert Path(req.cwd).is_dir()  # the read-only checkout exists during the run
        return RunResult(
            outcome=self.outcome,
            result=self.plans.pop(0) if self.outcome == Outcome.SUCCEEDED else None,
            error=None if self.outcome == Outcome.SUCCEEDED else "boom",
            usage=Usage(input=500, output=300),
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


async def _tick(provider) -> None:
    w = Worker(lambda: provider, get_sessionmaker())
    await asyncio.gather(*await w.tick())


async def test_goal_to_approved_plan_creates_scheduled_tasks(client, session, project_id):
    r = await client.post(f"/api/projects/{project_id}/plans", json={"goal": "Sell items"})
    assert r.status_code == 201 and r.json()["status"] == "queued"
    plan_id = r.json()["id"]

    provider = PlanProvider()
    await _tick(provider)
    req = provider.requests[0]
    assert req.result_schema is planning.PLAN_SCHEMA
    assert req.tools == ["Read", "Glob", "Grep"]
    assert req.model == "claude-opus-5-5"  # first plan of a new project
    assert "Goal:\nSell items" in req.prompt and "- backend_dev:" in req.prompt
    assert "reviewer:" not in req.prompt  # pipeline agents are not assignable
    assert "README.md" in req.prompt  # repo tree
    assert not Path(req.cwd).exists()  # checkout removed afterwards

    plan = (await client.get(f"/api/plans/{plan_id}")).json()
    assert plan["status"] == "pending_approval" and plan["approval_id"]
    assert (await client.get("/api/tasks", params={"project_id": project_id})).json() == []

    r = await client.post(f"/api/approvals/{plan['approval_id']}/decide", json={"approve": True})
    assert r.status_code == 200, r.text
    session.expire_all()
    tasks = (await session.scalars(select(Task).order_by(Task.id))).all()
    assert [t.title for t in tasks] == ["Add items API", "Items page"]
    t1, t2 = tasks
    assert t1.status == TaskStatus.READY and t2.status == TaskStatus.BACKLOG
    assert t1.scheduled and t2.scheduled and t1.plan_id == plan_id
    assert (t1.complexity, t1.risk, t1.complexity_reason) == (2, "low", "simple CRUD")
    assert t1.created_by == "cto" and t1.priority == 2
    ms = await session.scalar(select(Milestone))
    assert ms.title == "MVP" and t1.milestone_id == t2.milestone_id == ms.id
    detail = (await client.get(f"/api/tasks/{t2.id}")).json()
    assert detail["depends_on"] == [t1.id]
    assert (await client.get(f"/api/plans/{plan_id}")).json()["status"] == "approved"
    run = await session.scalar(select(Run).where(Run.kind == RunKind.PLAN))
    assert run.task_id is None and run.project_id == project_id and run.input_tokens == 500


async def test_reject_with_note_plans_again(client, session, project_id):
    r = await client.post(f"/api/projects/{project_id}/plans", json={"goal": "Sell items"})
    plan_id = r.json()["id"]
    provider = PlanProvider(plans=[_plan(), _plan()])
    await _tick(provider)
    ap = (await client.get(f"/api/plans/{plan_id}")).json()["approval_id"]
    await client.post(f"/api/approvals/{ap}/decide", json={"approve": False, "note": "No UI yet"})

    plans = (await client.get("/api/plans", params={"project_id": project_id})).json()
    assert [(p["status"], p["revision"]) for p in plans] == [("queued", 2), ("rejected", 1)]
    await _tick(provider)
    prompt = provider.requests[1].prompt
    assert "previous plan was rejected" in prompt and "My note: No UI yet" in prompt
    assert "- Items page" in prompt


async def test_invalid_plan_fails_and_can_be_retried(client, session, project_id):
    r = await client.post(f"/api/projects/{project_id}/plans", json={"goal": "x"})
    plan_id = r.json()["id"]
    bad = _plan()
    bad["tasks"][0]["agent"] = "ghost"
    await _tick(PlanProvider(plans=[bad]))
    plan = (await client.get(f"/api/plans/{plan_id}")).json()
    assert plan["status"] == "failed" and "ghost" in plan["error"]
    r = await client.post(f"/api/plans/{plan_id}/retry")
    assert r.json()["status"] == "queued"
    await _tick(PlanProvider())
    assert (await client.get(f"/api/plans/{plan_id}")).json()["status"] == "pending_approval"


async def test_plan_gate_off_applies_directly_and_reuses_duplicates(client, session, project_id):
    await set_setting(session, "approvals", {"approve_plan": False})
    await session.commit()
    existing = await client.post(
        "/api/tasks", json={"project_id": project_id, "title": "Add items API"}
    )
    await client.post(f"/api/projects/{project_id}/plans", json={"goal": "Sell items"})
    provider = PlanProvider()
    await _tick(provider)
    assert provider.requests[0].model == "claude-sonnet-5-5"  # project already has tasks
    session.expire_all()
    plan = await session.scalar(select(Plan))
    assert plan.status == PlanStatus.APPROVED
    tasks = (await session.scalars(select(Task).order_by(Task.id))).all()
    assert len(tasks) == 2  # "Add items API" reused, not duplicated
    detail = (await client.get(f"/api/tasks/{tasks[1].id}")).json()
    assert detail["depends_on"] == [existing.json()["id"]]


async def test_planner_drops_check_only_tasks_and_says_why(client, session, project_id):
    await set_setting(session, "approvals", {"approve_plan": False})
    await session.commit()
    plan = _plan()
    plan["tasks"].append(_check_task("t3", "Run all tests and lint", ["t2"]))
    await client.post(f"/api/projects/{project_id}/plans", json={"goal": "Sell items"})
    provider = PlanProvider(plans=[plan])
    await _tick(provider)
    assert "Never plan tasks that only run tests" in provider.requests[0].prompt
    session.expire_all()
    stored = await session.scalar(select(Plan))
    assert stored.status == PlanStatus.APPROVED and stored.plan["dropped"] == [
        "Run all tests and lint"
    ]
    titles = (await session.scalars(select(Task.title).order_by(Task.id))).all()
    assert titles == ["Add items API", "Items page"]


async def test_interrupted_planning_is_requeued(client, session, project_id):
    from app.worker.engine import recover_runs

    r = await client.post(f"/api/projects/{project_id}/plans", json={"goal": "x"})
    plan_id = r.json()["id"]
    plan = await session.get(Plan, plan_id)
    run = Run(kind=RunKind.PLAN, provider="claude_code", model="m", status="running")
    session.add(run)
    await session.flush()
    plan.status, plan.run_id = PlanStatus.PLANNING, run.id
    await session.commit()
    await recover_runs(session, all_running=True)
    session.expire_all()
    assert (await session.get(Plan, plan_id)).status == PlanStatus.QUEUED


def _web_task(agent: str = "backend_dev") -> dict:
    return {**_check_task("t3", "Research the TTS model license", ["t1"]), "agent": agent}


def test_web_tasks_go_to_the_researcher_or_are_dropped():
    assert planning.needs_web({"title": "Research F5-TTS license (go/no-go)"})
    assert planning.needs_web({"title": "Docs", "description": "Search the web for the API"})
    assert not planning.needs_web({"title": "Work offline", "description": "no internet needed"})

    plan = _plan()
    plan["tasks"].append(_web_task())
    assert planning.route_web_tasks(plan, ["researcher"]) == []
    assert plan["tasks"][2]["agent"] == "researcher"
    assert planning.validate(plan, {*AGENTS, "researcher"}, {"researcher"}) == []

    plan = _plan()
    plan["tasks"].append(_web_task())
    plan["tasks"][1]["depends_on"] = ["t3"]
    assert "needs the web" in " ".join(planning.validate(plan, AGENTS, set()))
    assert planning.route_web_tasks(plan, []) == ["Research the TTS model license"]
    assert [t["key"] for t in plan["tasks"]] == ["t1", "t2"]
    assert plan["tasks"][1]["depends_on"] == ["t1"]  # rewired past the dropped task
    assert "researcher" in planning.team_text([]) and "~10 agent rounds" in planning.team_text([])


async def test_planner_asks_me_when_web_research_has_no_researcher(client, session, project_id):
    from app.db.models import Agent, Approval

    await set_setting(session, "approvals", {"approve_plan": False})
    researcher = await session.scalar(select(Agent).where(Agent.key == "researcher"))
    researcher.enabled = False
    await session.commit()
    plan = _plan()
    plan["tasks"].append(_web_task())
    await client.post(f"/api/projects/{project_id}/plans", json={"goal": "Sell items"})
    provider = PlanProvider(plans=[plan])
    await _tick(provider)
    assert "go only to the researcher" in provider.requests[0].prompt
    session.expire_all()
    stored = await session.scalar(select(Plan))
    assert stored.status == PlanStatus.APPROVED
    assert stored.plan["needs_web"] == ["Research the TTS model license"]
    titles = (await session.scalars(select(Task.title).order_by(Task.id))).all()
    assert titles == ["Add items API", "Items page"]
    ap = await session.scalar(select(Approval).where(Approval.plan_id == stored.id))
    assert "researcher is disabled" in ap.payload["message"]
