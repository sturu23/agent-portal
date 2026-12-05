"""CTO triage of blocked tasks: one run per task, four possible decisions."""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import dag, triage
from app.core import tasks as task_core
from app.core.events import commit
from app.core.providers.base import Outcome, RunRequest, RunResult, Usage
from app.core.settings_store import get_setting, set_setting
from app.db.enums import RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Approval, Event, Run, Task
from app.db.session import get_sessionmaker
from app.worker.engine import Worker

S = TaskStatus


def _decision(decision="rewrite", **over) -> dict:
    return {"status": "done", "decision": decision, "reason": "brief was vague", **over}


def _sub(key, title, **over) -> dict:
    return {
        "key": key,
        "title": title,
        "description": "part",
        "acceptance_criteria": ["works"],
        "agent": "backend_dev",
        "depends_on": [],
        "complexity": 2,
        "risk": "low",
        "reason": "small",
        **over,
    }


@dataclass
class TriageProvider:
    decisions: list[dict] = field(default_factory=lambda: [_decision(description="Do X exactly")])
    outcome: Outcome = Outcome.SUCCEEDED
    requests: list[RunRequest] = field(default_factory=list)
    kind = "claude_code"

    async def run(self, req, on_step, should_cancel) -> RunResult:
        self.requests.append(req)
        ok = self.outcome == Outcome.SUCCEEDED
        return RunResult(
            outcome=self.outcome,
            result=self.decisions.pop(0) if ok else None,
            error=None if ok else "boom",
            usage=Usage(input=300, output=80),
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
async def agent_ids(session) -> dict[str, int]:
    rows = (await session.execute(select(Agent.key, Agent.id))).all()
    return {k: i for k, i in rows}


async def blocked_task(session, project_id, agent_ids, title="Add search", **over) -> int:
    fields = {
        "project_id": project_id,
        "title": title,
        "description": "vague brief",
        "acceptance_criteria": ["search works"],
        "assigned_agent_id": agent_ids["backend_dev"],
        "status": S.BLOCKED,
        "blocked_reason": "rejected in 2 review rounds",
        "blocked_stage": "dev",
        "feedback": "reviewer: search.py:3 wrong index",
        "feedback_kind": "review",
        "needs_triage": True,
        "scheduled": True,
        "review_round": 2,
        "fail_count_by_model": {"claude-sonnet-5-5": 2},
    }
    t = Task(**{**fields, **over})
    session.add(t)
    await session.flush()
    tid = t.id
    await commit(session)
    return tid


async def tick(provider) -> None:
    w = Worker(lambda: provider, get_sessionmaker())
    await asyncio.gather(*await w.tick())


async def task(session, tid) -> Task:
    session.expire_all()
    return await session.get(Task, tid)


async def test_rewrite_resets_the_task_and_runs_it_again(session, project_id, agent_ids):
    tid = await blocked_task(session, project_id, agent_ids)
    provider = TriageProvider(
        [_decision(description="Add /search?q= using the items index", acceptance_criteria=["q=a"])]
    )
    await tick(provider)

    req = provider.requests[0]
    assert req.tools == [] and req.result_schema is triage.TRIAGE_SCHEMA
    assert "rejected in 2 review rounds" in req.prompt and "wrong index" in req.prompt
    assert "- backend_dev:" in req.prompt and "- reviewer:" not in req.prompt
    t = await task(session, tid)
    assert t.status == S.READY and t.scheduled and not t.needs_triage and t.triage_count == 1
    assert t.description == "Add /search?q= using the items index"
    assert t.acceptance_criteria == ["q=a"]
    assert (t.review_round, t.fail_count_by_model) == (0, {})
    assert t.feedback_kind == "triage" and "wrong index" in t.feedback
    run = await session.scalar(select(Run).where(Run.kind == RunKind.TRIAGE))
    assert run.task_id == tid and run.status == RunStatus.SUCCEEDED
    ev = await session.scalar(select(Event).where(Event.type == "task.triaged"))
    assert ev.data["decision"] == "rewrite"


async def test_reassign_changes_the_agent(session, project_id, agent_ids):
    tid = await blocked_task(session, project_id, agent_ids)
    await tick(TriageProvider([_decision("reassign", agent="frontend_dev")]))
    t = await task(session, tid)
    assert t.assigned_agent_id == agent_ids["frontend_dev"] and t.status == S.READY


async def test_split_replaces_the_task_and_moves_its_dependents(session, project_id, agent_ids):
    tid = await blocked_task(session, project_id, agent_ids, branch="task/99-add-search")
    later = Task(project_id=project_id, title="Use search", status=S.BACKLOG, scheduled=True)
    session.add(later)
    await session.flush()
    await dag.set_dependencies(session, later, [tid])
    later_id = later.id
    await commit(session)

    subtasks = [_sub("s1", "Search index"), _sub("s2", "Search endpoint", depends_on=["s1"])]
    await tick(TriageProvider([_decision("split", subtasks=subtasks)]))

    original = await task(session, tid)
    assert original.status == S.CANCELLED and original.triage_count == 1
    parts = (await session.scalars(select(Task).where(Task.parent_task_id == tid))).all()
    first, second = sorted(parts, key=lambda p: p.id)
    assert (first.title, second.title) == ("Search index", "Search endpoint")
    assert all(p.triage_count == 1 and p.scheduled for p in parts)
    assert first.status == S.READY and second.status == S.BACKLOG
    assert await dag.dependency_ids(session, second.id) == [first.id]
    # whoever waited for the split task now waits for its last piece only
    assert await dag.dependency_ids(session, later_id) == [second.id]
    # the first piece continues on the split task's branch, with its partial work
    assert first.branch == "task/99-add-search" and second.branch is None
    assert first.feedback_kind == "stopped" and f"task #{tid}" in first.feedback


async def test_escalate_asks_me_and_my_answer_goes_to_the_developer(
    client, session, project_id, agent_ids
):
    tid = await blocked_task(session, project_id, agent_ids)
    await tick(TriageProvider([_decision("escalate", question="Postgres or SQLite?")]))
    t = await task(session, tid)
    assert t.status == S.BLOCKED and t.triage_count == 1 and not t.needs_triage
    ap = await session.scalar(select(Approval).where(Approval.task_id == tid))
    assert ap.kind == "blocked" and "Postgres or SQLite?" in ap.payload["message"]

    r = await client.post(
        f"/api/approvals/{ap.id}/decide", json={"approve": True, "note": "Use Postgres"}
    )
    assert r.status_code == 200, r.text
    t = await task(session, tid)
    assert t.status == S.READY and t.feedback == "Use Postgres" and t.feedback_kind == "answer"


@pytest.mark.parametrize(
    "bad",
    [
        _decision("rewrite"),  # no new description
        _decision("reassign", agent="nobody"),
        _decision("split", subtasks=[_sub("s1", "Only one")]),
        _decision("split", subtasks=[_sub("s1", "A", agent="nobody"), _sub("s2", "B")]),
    ],
)
async def test_unusable_decisions_fall_back_to_asking_me(session, project_id, agent_ids, bad):
    tid = await blocked_task(session, project_id, agent_ids)
    await tick(TriageProvider([bad]))
    t = await task(session, tid)
    assert t.status == S.BLOCKED and t.triage_count == 1
    assert await session.scalar(select(Approval).where(Approval.task_id == tid)) is not None
    assert (await session.scalars(select(Task).where(Task.parent_task_id == tid))).all() == []


async def test_at_most_one_triage_per_task(session, project_id, agent_ids):
    tid = await blocked_task(session, project_id, agent_ids)
    provider = TriageProvider([_decision("escalate", question="?")])
    await tick(provider)
    await tick(provider)  # still blocked, but already triaged
    assert len(provider.requests) == 1

    t = await task(session, tid)
    task_core.block_for_triage(session, t, actor="system", reason="again")
    assert not t.needs_triage  # triage_count is 1: never flagged again


async def test_failed_triage_leaves_the_task_to_me_without_retrying(session, project_id, agent_ids):
    tid = await blocked_task(session, project_id, agent_ids)
    provider = TriageProvider(outcome=Outcome.PROVIDER_ERROR)
    await tick(provider)
    await tick(provider)
    assert len(provider.requests) == 1
    t = await task(session, tid)
    assert t.status == S.BLOCKED and t.triage_count == 1
    assert await session.scalar(select(Event).where(Event.type == "task.triage_failed"))


async def test_plain_blocks_are_not_triaged_and_leaving_blocked_clears_the_flag(
    session, project_id, agent_ids
):
    t = Task(project_id=project_id, title="Needs env", status=S.READY)
    session.add(t)
    await session.flush()
    task_core.change_status(session, t, S.BLOCKED, actor="system", reason="environment error")
    assert not t.needs_triage
    t.needs_triage = True
    task_core.change_status(session, t, S.READY, actor="user")
    assert not t.needs_triage
    await commit(session)
    provider = TriageProvider()
    await tick(provider)
    assert provider.requests == []


async def test_triage_can_be_switched_off(session, project_id, agent_ids):
    cfg = await get_setting(session, "goals")
    await set_setting(session, "goals", {**cfg, "triage": False})
    await commit(session)
    await blocked_task(session, project_id, agent_ids)
    provider = TriageProvider()
    await tick(provider)
    assert provider.requests == []


async def test_budget_triage_raises_once_or_asks_me(session, project_id, agent_ids):
    reason = "token budget reached: 210k of 200k tokens"
    tid = await blocked_task(session, project_id, agent_ids, blocked_reason=reason, complexity=3)
    provider = TriageProvider([_decision("raise_budget", reason="tests pass, one file left")])
    await tick(provider)
    assert "tokens used (cache reads at 10%): 0k of a 200k budget" in provider.requests[0].prompt
    assert "`split` (preferred)" in provider.requests[0].prompt
    t = await task(session, tid)
    assert t.token_budget == 300_000 and t.status == S.READY and "300k" in t.feedback

    # a second raise (or a rewrite) on an over-budget task asks me instead
    tid2 = await blocked_task(session, project_id, agent_ids, title="Other", blocked_reason=reason,
                              token_budget=300_000)  # fmt: skip
    await tick(TriageProvider([_decision("raise_budget")]))
    t2 = await task(session, tid2)
    assert t2.status == S.BLOCKED and t2.token_budget == 300_000 and t2.triage_count == 1
    tid3 = await blocked_task(session, project_id, agent_ids, title="Third", blocked_reason=reason)
    await tick(TriageProvider([_decision("rewrite", description="again")]))
    t3 = await task(session, tid3)
    assert t3.status == S.BLOCKED and t3.description == "vague brief"
