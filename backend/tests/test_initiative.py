"""Own initiative: code decides whether asking is worth it; one CTO run; no verification."""

import asyncio
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import demos, goals, initiative, planning, usage
from app.core.events import commit
from app.core.providers.base import Outcome, RunRequest, RunResult, Usage
from app.core.settings_store import get_setting, set_setting
from app.db.enums import DemoStatus, PlanStatus, TaskStatus
from app.db.models import Demo, Plan, Project, Task
from app.db.session import get_sessionmaker
from app.worker.engine import Worker

PROPOSAL = {
    "status": "done",
    "verdict": "propose",
    "goal": "Show a clear error",
    "why": "users see a blank page",
    "tasks": [
        {
            "key": "i1",
            "title": "Show an error message",
            "description": "on failure",
            "acceptance_criteria": ["message shown"],
            "agent": "backend_dev",
            "depends_on": [],
            "complexity": 2,
            "risk": "low",
            "reason": "small",
        }
    ],
}
NOTHING = {"status": "done", "verdict": "nothing", "why": "all good"}


@dataclass
class IdeaProvider:
    answer: dict = field(default_factory=lambda: PROPOSAL)
    requests: list[RunRequest] = field(default_factory=list)
    kind = "claude_code"

    async def run(self, req, on_step, should_cancel) -> RunResult:
        self.requests.append(req)
        return RunResult(
            outcome=Outcome.SUCCEEDED, result=self.answer, usage=Usage(input=300, output=50)
        )


@pytest.fixture(autouse=True)
def worktree_root(monkeypatch, tmp_path) -> Path:
    root = tmp_path / "worktrees"
    monkeypatch.setattr(get_settings(), "worktree_root", str(root))
    return root


async def configure(session, **over) -> None:
    cfg = await get_setting(session, "initiative")
    await set_setting(session, "initiative", {**cfg, "enabled": True, **over})
    await commit(session)


async def set_weekly(session, pct: float) -> None:
    account = await usage.claude_account(session)
    resets = (datetime.now(UTC) + timedelta(days=3)).isoformat()
    account.meta = {
        **(account.meta or {}),
        "usage": {"seven_day_pct": pct, "seven_day_resets_at": resets},
    }
    await commit(session)


@pytest.fixture
async def project(client, session, git_repo: Path) -> Project:
    r = await client.post("/api/projects", json={"name": "Shop", "repo_path": str(git_repo)})
    p = await session.get(Project, r.json()["id"])
    p.goals = "Sell items"
    await commit(session)
    await set_weekly(session, 10)
    await configure(session)
    return p


async def tick(provider) -> None:
    w = Worker(lambda: provider, get_sessionmaker())
    await asyncio.gather(*await w.tick())


async def test_off_by_default(session, project):
    await configure(session, enabled=False)
    assert await initiative.next_project(session) is None


async def test_stops_at_the_weekly_share_and_when_usage_is_unknown(session, project):
    assert await initiative.next_project(session) is not None
    await set_weekly(session, 50)
    assert await initiative.next_project(session) is None
    account = await usage.claude_account(session)
    account.meta = {}
    await commit(session)
    assert await initiative.next_project(session) is None


async def test_waits_while_there_is_unfinished_work(session, project):
    session.add(Task(project_id=project.id, title="Stuck", status=TaskStatus.BLOCKED))
    await commit(session)
    assert await initiative.next_project(session) is None


async def test_nothing_is_not_asked_again_about_the_same_code(session, project):
    provider = IdeaProvider(answer=NOTHING)
    await tick(provider)
    await tick(provider)

    assert len(provider.requests) == 1
    assert provider.requests[0].tools == []
    assert (await session.scalars(select(Plan))).all() == []


async def test_proposal_respects_the_plan_approval_gate(session, project):
    project.config = {**(project.config or {}), "approvals": {"approve_plan": True}}
    await commit(session)
    await tick(IdeaProvider())

    session.expire_all()
    assert (await session.scalar(select(Plan))).status == PlanStatus.PENDING_APPROVAL
    assert (await session.scalars(select(Task))).all() == []


async def test_proposal_creates_a_goal_with_tasks(session, project):
    project.config = {**(project.config or {}), "approvals": {"approve_plan": False}}
    await commit(session)
    provider = IdeaProvider()
    await tick(provider)

    session.expire_all()
    plan = await session.scalar(select(Plan))
    assert plan.status == PlanStatus.APPROVED
    assert plan.verification == {"initiative": True}
    task = await session.scalar(select(Task).where(Task.plan_id == plan.id))
    assert task.title == "Show an error message"
    assert len(provider.requests) == 1  # no separate planning run


async def test_own_goal_is_not_verified_by_the_cto(session, project):
    smoke = await get_setting(session, "smoke")
    await set_setting(session, "smoke", {**smoke, "enabled": False})
    plan = Plan(
        project_id=project.id,
        goal="x",
        status=PlanStatus.APPROVED,
        plan={},
        verification={"initiative": True},
    )
    session.add(plan)
    await session.flush()
    session.add(Task(project_id=project.id, plan_id=plan.id, title="t", status=TaskStatus.DONE))
    await commit(session)

    await goals.mark_ready(session)

    assert plan.status == PlanStatus.COMPLETED


async def add_demo(session, project, folder: Path) -> None:
    (folder / "backend-1.png").write_bytes(b"png-1")
    session.add(
        Demo(
            project_id=project.id,
            kind="goal",
            title="d",
            status=DemoStatus.READY,
            capture={"dir": str(folder), "screenshots": [{"file": "backend-1.png"}]},
            ready_at=datetime.now(UTC),
            seen_at=datetime.now(UTC),
        )
    )
    await commit(session)


async def test_looks_at_the_app_only_when_it_changed(session, project, tmp_path):
    await add_demo(session, project, tmp_path)
    provider = IdeaProvider(answer=NOTHING)
    await tick(provider)
    await tick(provider)

    assert len(provider.requests) == 1
    req = provider.requests[0]
    assert req.tools == ["Read"] and req.allowed_tools == []
    assert "ui-1.png" in req.prompt
    assert await initiative.new_screens(session, project.id) == ([], None)

    (tmp_path / "backend-1.png").write_bytes(b"png-2")
    assert (await initiative.new_screens(session, project.id))[0]


async def test_after_a_design_goal_it_waits_for_me(session, project, tmp_path):
    project.config = {**(project.config or {}), "approvals": {"approve_plan": False}}
    await commit(session)
    await add_demo(session, project, tmp_path)
    await tick(IdeaProvider(answer={**PROPOSAL, "design": True}))
    (tmp_path / "backend-1.png").write_bytes(b"png-2")

    assert await initiative.new_screens(session, project.id) == ([], None)

    await planning.create_plan(session, project, "make it blue")
    await commit(session)
    assert (await initiative.new_screens(session, project.id))[0]


async def test_design_idea_without_seeing_the_app_is_dropped(session, project):
    await tick(IdeaProvider(answer={**PROPOSAL, "design": True}))

    session.expire_all()
    assert (await session.scalars(select(Plan))).all() == []


async def test_always_mode_keeps_asking_but_never_in_a_tight_loop(session, project, monkeypatch):
    await configure(session, always=True, max_per_day=1, max_weekly_pct=92)
    await set_weekly(session, 80)
    pacing = await get_setting(session, "pacing")
    await set_setting(session, "pacing", {**pacing, "enabled": False})
    await commit(session)
    provider = IdeaProvider(answer=NOTHING)
    await tick(provider)
    await tick(provider)
    assert len(provider.requests) == 1  # same code, just asked
    assert provider.requests[0].system_prompt == initiative.KEEP_GOING_SYSTEM
    assert provider.requests[0].result_schema["properties"]["verdict"]["enum"] == ["propose"]

    monkeypatch.setattr(initiative, "SAME_CODE_WAIT", timedelta(minutes=-5))
    await tick(provider)
    assert len(provider.requests) == 2  # past the daily limit

    await set_weekly(session, 92)
    assert await initiative.next_project(session) is None


async def test_always_mode_works_around_stuck_tasks(session, project):
    await configure(session, always=True)
    stuck = Task(project_id=project.id, title="Stuck", status=TaskStatus.BLOCKED)
    waiting = Task(project_id=project.id, title="After", scheduled=True)
    session.add_all([stuck, waiting])
    await commit(session)
    assert await initiative.next_project(session) is not None
    assert "do not redo" in await initiative.build_prompt(session, project)

    stuck.needs_triage = True  # the CTO is about to look at it
    await commit(session)
    assert await initiative.next_project(session) is None

    stuck.needs_triage = False
    session.add_all(
        Task(project_id=project.id, title=f"s{n}", status=TaskStatus.BLOCKED)
        for n in range(initiative.MAX_STUCK - 1)
    )
    await commit(session)
    assert await initiative.next_project(session) is None


async def test_own_goals_make_at_most_one_demo_a_day(session, project):
    def plan(**verification):
        return Plan(project_id=project.id, goal="g", plan={}, verification=verification)

    first, second, mine = plan(initiative=True), plan(initiative=True), plan()
    session.add_all([first, second, mine])
    await session.flush()

    assert await demos.goal_completed(session, first) is not None
    assert await demos.goal_completed(session, second) is None
    assert await demos.goal_completed(session, mine) is not None  # my goals always get one
