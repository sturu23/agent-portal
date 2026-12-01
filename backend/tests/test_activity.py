"""Activity overview: agent status, live steps, task pipeline (one request) + live frames."""

import asyncio
import json
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core import activity
from app.core import event_stream as es
from app.core.events import publish_live
from app.core.providers.base import Step, Usage
from app.db.enums import RunKind, RunStatus, StepType, TaskStatus
from app.db.models import Agent, Project, Run, RunStep, Task
from app.db.session import get_sessionmaker
from app.worker.runner import record_step

S = TaskStatus


@pytest.mark.parametrize(
    ("type_", "tool", "inp", "out", "expected"),
    [
        ("tool_use", "Read", r'{"file_path": "E:\\x\\tts.py"}', None, "Reading tts.py"),
        ("tool_use", "Edit", '{"file_path": "/w/app.py", "old_string": "a', None, "Editing app.py"),
        (
            "tool_use",
            "Write",
            '{"file_path": "src/new.ts", "content": "x"}',
            None,
            "Writing new.ts",
        ),
        ("tool_use", "Grep", '{"pattern": "def main"}', None, "Searching for \u201cdef main\u201d"),
        ("tool_use", "Bash", '{"command": "pytest -q"}', None, "Running pytest -q"),
        ("tool_use", "WebFetch", '{"url": "https://docs.x.dev/a"}', None, "Reading docs.x.dev"),
        ("tool_use", "StructuredOutput", "{}", None, "Writing up the result"),
        ("tool_use", "Mystery", None, None, "Using Mystery"),
        ("text", None, None, "I will   add\nthe endpoint.", "I will add the endpoint."),
        ("tool_result", None, None, "file contents", None),
        ("tool_result", None, None, "ERROR: no such file", "Tool error: no such file"),
        ("system", None, "{}", None, "Starting up"),
    ],
)
def test_describe_step(type_, tool, inp, out, expected):
    assert activity.describe_step(type_, tool, inp, out) == expected


def _task(**kw) -> Task:
    base = {"labels": [], "merge_approved_at": None, "blocked_stage": None, "feedback_kind": None}
    return Task(**{**base, **kw})


def _states(task: Task, **kw) -> dict[str, str]:
    args = {"dev_running": False, "security_running": False, "has_merge": False, **kw}
    return {s["key"]: s["state"] for s in activity.stages(task, **args)}


def test_stages():
    assert _states(_task(status=S.READY)) == {
        "developer": "waiting",
        "checks": "pending",
        "review": "pending",
        "approval": "pending",
        "merged": "pending",
    }
    assert _states(_task(status=S.IN_PROGRESS), dev_running=True)["developer"] == "running"
    s = _states(_task(status=S.REVIEW, labels=["sensitive"]), security_running=True)
    assert (s["review"], s["security"], s["approval"]) == ("done", "running", "pending")
    assert _states(_task(status=S.AWAITING_APPROVAL))["approval"] == "waiting"
    merging = _task(status=S.AWAITING_APPROVAL, merge_approved_at=datetime.now(UTC))
    assert _states(merging)["merged"] == "running"
    assert set(_states(_task(status=S.DONE), has_merge=True).values()) == {"done"}
    assert _states(_task(status=S.DONE))["merged"] == "skipped"
    blocked = _states(_task(status=S.BLOCKED, blocked_stage="dev", feedback_kind="review"))
    assert (blocked["checks"], blocked["review"]) == ("done", "failed")
    assert _states(_task(status=S.BLOCKED, blocked_stage="merge"))["merged"] == "failed"
    assert _states(_task(status=S.FAILED))["developer"] == "failed"


async def _agent(session, key: str) -> Agent:
    return await session.scalar(select(Agent).where(Agent.key == key))


async def test_overview_endpoint(client, session, git_repo: Path):
    p = Project(name="Shop", slug="shop", repo_path=str(git_repo))
    session.add(p)
    await session.flush()
    dev = await _agent(session, "backend_dev")
    fe = await _agent(session, "frontend_dev")
    qa = await _agent(session, "qa")
    now = datetime.now(UTC)

    working = Task(project_id=p.id, title="Add TTS", status=S.IN_PROGRESS, assigned_agent_id=dev.id)
    waiting = Task(project_id=p.id, title="Page", status=S.REVIEW, assigned_agent_id=fe.id)
    blocked = Task(
        project_id=p.id,
        title="Tests",
        status=S.BLOCKED,
        blocked_reason="which DB?",
        blocked_stage="dev",
        assigned_agent_id=qa.id,
    )
    old = Task(project_id=p.id, title="Old", status=S.DONE, assigned_agent_id=dev.id)
    session.add_all([working, waiting, blocked, old])
    await session.flush()
    run = Run(
        task_id=working.id,
        project_id=p.id,
        agent_id=dev.id,
        kind=RunKind.DEV,
        provider="claude_code",
        model="claude-sonnet-5-5",
        status=RunStatus.RUNNING,
        started_at=now,
        input_tokens=100,
        output_tokens=20,
    )
    done = Run(
        task_id=old.id,
        project_id=p.id,
        agent_id=dev.id,
        kind=RunKind.DEV,
        provider="claude_code",
        model="claude-haiku-5-5",
        status=RunStatus.SUCCEEDED,
        result={"status": "done", "summary": "Did it"},
        output_tokens=5,
        duration_ms=1200,
        finished_at=now,
    )
    session.add_all([run, done])
    await session.flush()
    steps = [
        ("system", None, "{}", None),
        ("tool_use", "Read", '{"file_path": "a/tts.py"}', None),
        ("tool_result", None, None, "contents"),
        ("tool_use", "Edit", '{"file_path": "a/app.py"}', None),
        ("tool_use", "Bash", '{"command": "pytest"}', None),
    ]
    for i, (t, tool, inp, out) in enumerate(steps, 1):
        session.add(
            RunStep(
                run_id=run.id, seq=i, type=t, tool_name=tool, input_excerpt=inp, output_excerpt=out
            )
        )
    old.updated_at = now - timedelta(days=2)  # outside the 24h window
    await session.commit()

    r = await client.get("/api/activity/overview")
    assert r.status_code == 200, r.text
    body = r.json()
    agents = {a["key"]: a for a in body["agents"]}
    assert "architect" not in agents  # disabled agents are not shown

    a = agents["backend_dev"]
    assert a["status"] == "working"
    cur = a["current"]
    assert (cur["task_id"], cur["task_title"], cur["project_name"]) == (
        working.id,
        "Add TTS",
        "Shop",
    )
    assert cur["tokens"] == 120 and cur["model"] == "claude-sonnet-5-5"
    assert [s["text"] for s in a["steps"]] == ["Reading tts.py", "Editing app.py", "Running pytest"]
    assert a["recent"][0]["task_title"] == "Old" and a["recent"][0]["summary"] == "Did it"
    assert a["recent"][0]["tokens"] == 5

    assert agents["frontend_dev"]["status"] == "waiting"
    assert agents["frontend_dev"]["detail"] == "waiting for review"
    assert agents["frontend_dev"]["focus_task"]["task_id"] == waiting.id
    assert agents["qa"]["status"] == "blocked" and agents["qa"]["detail"] == "which DB?"
    assert agents["reviewer"]["status"] == "idle" and agents["reviewer"]["current"] is None

    [group] = body["pipeline"]
    assert group["project_name"] == "Shop"
    rows = {t["title"]: t for t in group["tasks"]}
    assert set(rows) == {"Add TTS", "Page", "Tests"}  # old done task (2 days) left out
    stages = {s["key"]: s["state"] for s in rows["Add TTS"]["stages"]}
    assert stages["developer"] == "running" and stages["checks"] == "pending"
    assert {s["key"]: s["state"] for s in rows["Page"]["stages"]}["review"] == "running"


async def test_record_step_updates_tokens_and_publishes_live(session, fake_redis):
    dev = await _agent(session, "backend_dev")
    run = Run(
        agent_id=dev.id, kind=RunKind.DEV, provider="claude_code", model="m", status="running"
    )
    session.add(run)
    await session.commit()
    run_id = run.id
    step = Step(
        StepType.TOOL_USE,
        tool_name="Read",
        input_excerpt='{"file_path": "x/tts.py"}',
        usage=Usage(input=10, output=5, cache_read=100, cache_write=0),
    )
    await record_step(get_sessionmaker(), run_id, 1, step)
    session.expire_all()
    run = await session.get(Run, run_id)
    assert (run.input_tokens, run.output_tokens, run.cache_read_tokens) == (10, 5, 100)
    [(_, msg)] = fake_redis.published
    frame = json.loads(msg)
    assert frame["live"] == "step" and frame["run_id"] == run_id and "id" not in frame
    assert frame["text"] == "Reading tts.py" and frame["tokens"] == 115


async def test_stream_forwards_step_frames_without_an_id(session, fake_redis, monkeypatch):
    monkeypatch.setattr(es, "POLL_S", 0.05)
    gen = es.event_stream(None, client_factory=lambda: fake_redis)
    await anext(gen)  # hello
    await publish_live({"live": "step", "run_id": 7, "text": "Reading a.py"})
    frame = await asyncio.wait_for(anext(gen), 2)
    assert frame.startswith("event: step\ndata: ") and "id:" not in frame
    assert json.loads(frame.split("data: ", 1)[1])["text"] == "Reading a.py"
    await gen.aclose()
