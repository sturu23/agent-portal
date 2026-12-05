"""Demo checkpoints: creation, capture, summary, feedback, pause, live preview (fakes only)."""

import asyncio
import os
import sys
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core import demos, envs, preview, screenshots, smoke
from app.core.events import commit
from app.core.providers.base import Outcome, RunRequest, RunResult, Usage
from app.core.settings_store import get_setting, set_setting
from app.db.enums import (
    DemoStatus,
    MilestoneStatus,
    PlanStatus,
    ProjectStatus,
    RunKind,
    RunStatus,
    TaskStatus,
)
from app.db.models import Agent, Demo, Event, Milestone, Plan, Project, Run, Task
from app.db.session import get_sessionmaker
from app.worker.engine import Worker
from app.worker.previewer import Previews

GEORGIAN = "აპლიკაცია კითხულობს ქართულ ტექსტს ხმამაღლა. " * 3
WEB_APP = {
    "name": "web",
    "kind": "frontend",
    "cmd": "python -m http.server {port} --bind 127.0.0.1",
    "probes": ["/"],
}
FASTAPI_APP = """
from fastapi import FastAPI

app = FastAPI()


@app.get("/items", summary="List items")
def items():
    return [{"id": 1, "name": "apple"}]


@app.post("/items")
def add():
    return {"ok": True}
"""


def _follow_up_task(key="f1", **over) -> dict:
    return {
        "key": key,
        "title": "Bigger play button",
        "description": "Make the play button bigger",
        "acceptance_criteria": ["button is 48px"],
        "agent": "frontend_dev",
        "depends_on": [],
        "complexity": 1,
        "risk": "low",
        "reason": "small",
        **over,
    }


@dataclass
class DemoProvider:
    """CTO verdict `complete`, Georgian summaries, scripted feedback answers."""

    feedback_tasks: list[dict] = field(default_factory=lambda: [_follow_up_task()])
    summary: str = GEORGIAN
    summary_outcome: Outcome = Outcome.SUCCEEDED
    summary_requests: list[RunRequest] = field(default_factory=list)
    feedback_requests: list[RunRequest] = field(default_factory=list)
    verify_requests: list[RunRequest] = field(default_factory=list)
    kind = "claude_code"

    async def run(self, req, on_step, should_cancel) -> RunResult:
        if req.result_schema is demos.SUMMARY_SCHEMA:
            self.summary_requests.append(req)
            ok = self.summary_outcome == Outcome.SUCCEEDED
            return RunResult(
                outcome=self.summary_outcome,
                result={"status": "done", "summary": self.summary} if ok else None,
                error=None if ok else "boom",
                usage=Usage(input=300, output=120),
            )
        if req.result_schema is demos.FEEDBACK_SCHEMA:
            self.feedback_requests.append(req)
            result = {"status": "done", "summary": "Bigger button", "tasks": self.feedback_tasks}
            return RunResult(outcome=Outcome.SUCCEEDED, result=result)
        self.verify_requests.append(req)
        verdict = {"status": "done", "verdict": "complete", "summary": "Goal met", "gaps": []}
        return RunResult(outcome=Outcome.SUCCEEDED, result=verdict)


@pytest.fixture(autouse=True)
def dirs(monkeypatch, tmp_path) -> Path:
    monkeypatch.setattr(get_settings(), "worktree_root", str(tmp_path / "worktrees"))
    monkeypatch.setattr(get_settings(), "run_dir", str(tmp_path / "run"))
    return tmp_path


@pytest.fixture(autouse=True)
async def smoke_off(session):
    cfg = await get_setting(session, "smoke")
    await set_setting(session, "smoke", {**cfg, "enabled": False})
    await commit(session)


@pytest.fixture
def fake_shots(monkeypatch):
    """Screenshots without a browser: write a tiny file per page."""
    calls = []

    def shoot(base_url, paths, out_dir, prefix):
        calls.append((base_url, list(paths)))
        shots = []
        for n, p in enumerate(paths, 1):
            name = f"{prefix}-{n}.png"
            (out_dir / name).write_bytes(b"\x89PNG fake")
            shots.append({"path": p, "file": name, "title": "Home"})
        return shots, ""

    monkeypatch.setattr(screenshots, "shoot", shoot)
    return calls


@pytest.fixture
async def project_id(client, git_repo: Path) -> int:
    r = await client.post("/api/projects", json={"name": "Reader", "repo_path": str(git_repo)})
    return r.json()["id"]


@pytest.fixture
async def dev_id(session) -> int:
    return await session.scalar(select(Agent.id).where(Agent.key == "frontend_dev"))


async def add_task(session, project_id, dev_id, plan_id, n, status, milestone_id=None) -> Task:
    t = Task(
        project_id=project_id,
        plan_id=plan_id,
        milestone_id=milestone_id,
        title=f"Reader page {n}",
        assigned_agent_id=dev_id,
        status=status,
    )
    session.add(t)
    await session.flush()
    if status == TaskStatus.DONE:
        session.add(
            Run(
                task_id=t.id,
                project_id=project_id,
                agent_id=dev_id,
                kind=RunKind.DEV,
                provider="claude_code",
                model="claude-sonnet-5-5",
                status=RunStatus.SUCCEEDED,
                result={"summary": f"Built page {n}", "knowledge_notes": "Play button on /"},
            )
        )
        session.add(
            Event(
                project_id=project_id,
                task_id=t.id,
                actor="system",
                type="checks.passed",
                message="ok",
                data={
                    "results": [
                        {"name": "ruff", "passed": True, "code": 0, "note": ""},
                        {"name": "pytest", "passed": True, "code": 0, "note": "3 passed"},
                    ]
                },
            )
        )
    return t


async def make_plan(session, project_id, dev_id, statuses=(TaskStatus.DONE,), **kw) -> Plan:
    plan = Plan(
        project_id=project_id, goal="Read Georgian text aloud", status=PlanStatus.APPROVED,
        plan={}, **kw,
    )  # fmt: skip
    session.add(plan)
    await session.flush()
    for n, st in enumerate(statuses, 1):
        await add_task(session, project_id, dev_id, plan.id, n, st)
    await commit(session)
    return plan.id


async def tick(provider) -> Worker:
    w = Worker(lambda: provider, get_sessionmaker())
    await asyncio.gather(*await w.tick())
    return w


async def ticks(provider, n=3) -> None:
    for _ in range(n):
        await tick(provider)


async def get(session, model, id_):
    session.expire_all()
    return await session.get(model, id_)


async def only_demo(session) -> Demo:
    session.expire_all()
    rows = (await session.scalars(select(Demo))).all()
    assert len(rows) == 1, rows
    return rows[0]


# --- goal demo -----------------------------------------------------------------------------------


async def test_completed_goal_gets_a_georgian_demo_with_results(
    client, session, project_id, dev_id
):
    plan_id = await make_plan(session, project_id, dev_id, statuses=(TaskStatus.DONE,) * 2)
    p = DemoProvider(summary=" ".join(["სიტყვა"] * 200))
    await ticks(p)

    assert (await get(session, Plan, plan_id)).status == PlanStatus.COMPLETED
    demo = await only_demo(session)
    assert demo.kind == "goal" and demo.status == DemoStatus.READY and demo.plan_id == plan_id
    assert len(demo.summary.split()) == 151 and demo.summary.endswith("…")  # 150 words + …
    req = p.summary_requests[0]
    assert req.model == "claude-haiku-5-5" and req.tools == []
    assert "Built page 1" in req.prompt and "Play button on /" in req.prompt
    assert "Georgian" in req.prompt and "150 words" in req.prompt
    assert req.max_output_tokens == demos.SUMMARY_MAX_OUTPUT_TOKENS == 4000  # not the CTO's 1500
    tasks = demo.results["tasks"]
    assert [t["title"] for t in tasks] == ["Reader page 1", "Reader page 2"]
    assert {c["name"]: c["kind"] for c in tasks[0]["checks"]} == {"ruff": "check", "pytest": "test"}
    run = await session.scalar(select(Run).where(Run.kind == RunKind.DEMO))
    assert run.status == RunStatus.SUCCEEDED and run.input_tokens == 300

    types = (await session.scalars(select(Event.type).order_by(Event.id))).all()
    assert types.index("goal.completed") < types.index("demo.building") < types.index("demo.ready")

    # badge: unseen until I open it
    assert (await client.get("/api/demos/counts")).json() == {"unseen": 1}
    out = (await client.post(f"/api/demos/{demo.id}/seen")).json()
    assert out["seen_at"] and out["project_name"] == "Reader"
    assert (await client.get("/api/demos/counts")).json() == {"unseen": 0}
    listed = (await client.get(f"/api/demos?project_id={project_id}")).json()
    assert [d["id"] for d in listed] == [demo.id]


async def test_summary_failure_still_shows_the_demo(client, session, project_id, dev_id):
    await make_plan(session, project_id, dev_id)
    await ticks(DemoProvider(summary_outcome=Outcome.PROVIDER_ERROR))
    demo = await only_demo(session)
    assert demo.status == DemoStatus.READY and demo.summary is None and demo.summary_error


async def test_demos_can_be_switched_off(client, session, project_id, dev_id):
    await set_setting(session, "demos", {"enabled": False})
    await commit(session)
    await make_plan(session, project_id, dev_id)
    await ticks(DemoProvider())
    assert (await session.scalars(select(Demo))).all() == []


async def test_goal_demo_uses_the_smoke_runs_screenshots(
    client, session, project_id, dev_id, fake_shots
):
    cfg = await get_setting(session, "smoke")
    await set_setting(session, "smoke", {**cfg, "enabled": True})
    project = await session.get(Project, project_id)
    project.config = {"smoke": {"apps": [WEB_APP]}}
    await commit(session)
    plan_id = await make_plan(session, project_id, dev_id)
    await ticks(DemoProvider(), 4)  # smoke (+screenshots) -> CTO -> completed -> demo

    assert (await get(session, Plan, plan_id)).status == PlanStatus.COMPLETED
    assert fake_shots and fake_shots[0][1] == ["/"]
    demo = await only_demo(session)
    shot = demo.capture["screenshots"][0]
    assert shot["file"] == "web-1.png" and shot["app"] == "web"
    assert Path(demo.capture["dir"]) == demos.demo_dir(demo.id)  # moved out of the plan dir
    assert not demos.plan_capture_dir(plan_id).exists()
    assert demo.results["smoke"] == "web: ok (1 probes)"

    r = await client.get(f"/api/demos/{demo.id}/screenshots/web-1.png")
    assert r.status_code == 200 and r.content == b"\x89PNG fake"
    assert r.headers["content-type"] == "image/png"
    for bad in ("other.png", "..%2Fsecret.png", "web-1.txt"):
        assert (await client.get(f"/api/demos/{demo.id}/screenshots/{bad}")).status_code == 404


async def test_backend_capture_lists_endpoints_with_example_responses(tmp_path):
    (tmp_path / "requirements.txt").write_text("fastapi\nuvicorn\n")
    (tmp_path / "main.py").write_text(FASTAPI_APP)
    apps, _ = smoke.detect(tmp_path, {})
    capture = smoke.Capture(dir=tmp_path / "shots")
    env = envs.Env(root=Path("."), vars={}, python=Path(sys.executable))
    report = await smoke.run(apps, env, {"startup_timeout_s": 30}, capture)
    assert report.passed and report.capture is capture
    eps = {(e["method"], e["path"]) for e in capture.endpoints}
    assert eps == {("GET", "/items"), ("POST", "/items")}
    assert capture.endpoints[0]["summary"] in ("List items", "")
    ex = [e for e in capture.examples if e["path"] == "/items"][0]
    assert ex["status"] == 200 and '"apple"' in ex["body"] and "json" in ex["content_type"]
    assert capture.screenshots == []  # no route answers with HTML: no screenshots


HTML_APP = """
from fastapi import FastAPI
from fastapi.responses import HTMLResponse

app = FastAPI()


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def home():
    return "<h1>reader</h1>"


@app.get("/about", response_class=HTMLResponse)
def about():
    return "<p>about</p>"


@app.get("/api/voices")
def voices():
    return ["ka-GE"]


@app.get("/api/voices/{name}")
def voice(name: str):
    return name
"""


def _html_app(tmp_path: Path) -> list[smoke.App]:
    (tmp_path / "requirements.txt").write_text("fastapi\nuvicorn\n")
    (tmp_path / "main.py").write_text(HTML_APP)
    apps, _ = smoke.detect(tmp_path, {})
    return apps


async def test_backend_html_pages_get_screenshots(tmp_path, fake_shots):
    capture = smoke.Capture(dir=tmp_path / "shots")
    env = envs.Env(root=Path("."), vars={}, python=Path(sys.executable))
    report = await smoke.run(_html_app(tmp_path), env, {"startup_timeout_s": 30}, capture)
    assert report.passed
    # `/` is not in the OpenAPI document but is checked first; JSON routes are not pages
    assert fake_shots[0][1] == ["/", "/about"]
    assert [s["path"] for s in capture.screenshots] == ["/", "/about"]


async def test_preview_opens_the_html_page_and_links_the_api_docs(tmp_path):
    import httpx

    (app,) = _html_app(tmp_path)
    live = smoke.LiveApp(app, dict(os.environ), sys.executable)
    try:
        async with httpx.AsyncClient(base_url=live.base_url, timeout=10) as c:
            assert await live.start(c, 30) is None
        assert await preview.entry_url([live]) == live.base_url + "/"
        assert preview.docs_url([live]) == live.base_url + "/docs"
    finally:
        await live.stop()


async def test_preview_falls_back_to_the_first_html_route(tmp_path):
    import httpx

    (tmp_path / "requirements.txt").write_text("fastapi\nuvicorn\n")
    (tmp_path / "main.py").write_text(HTML_APP.replace('@app.get("/", ', '@app.get("/home", '))
    (app,) = smoke.detect(tmp_path, {})[0]
    live = smoke.LiveApp(app, dict(os.environ), sys.executable)
    try:
        async with httpx.AsyncClient(base_url=live.base_url, timeout=10) as c:
            assert await live.start(c, 30) is None
        assert await preview.entry_url([live]) == live.base_url + "/about"
    finally:
        await live.stop()


# --- milestone demo ------------------------------------------------------------------------------


async def test_finished_milestone_gets_a_demo_while_the_goal_goes_on(
    client, session, project_id, dev_id
):
    plan_id = await make_plan(session, project_id, dev_id, statuses=())
    m1 = Milestone(project_id=project_id, title="Text input page")
    m2 = Milestone(project_id=project_id, title="Audio playback")
    session.add_all([m1, m2])
    await session.flush()
    await add_task(session, project_id, dev_id, plan_id, 1, TaskStatus.DONE, m1.id)
    await add_task(session, project_id, dev_id, plan_id, 2, TaskStatus.CANCELLED, m1.id)
    last = await add_task(session, project_id, dev_id, plan_id, 3, TaskStatus.BACKLOG, m2.id)
    m1_id, m2_id, last_id = m1.id, m2.id, last.id
    await commit(session)

    p = DemoProvider()
    await ticks(p, 2)
    demo = await only_demo(session)
    assert (
        demo.kind == "milestone" and demo.milestone_id == m1_id and demo.title == "Text input page"
    )
    assert demo.status == DemoStatus.READY  # smoke is off: straight to the summary
    assert [t["title"] for t in demo.results["tasks"]] == ["Reader page 1"]
    assert "Milestone: Text input page" in p.summary_requests[0].prompt
    assert (await get(session, Milestone, m1_id)).status == MilestoneStatus.DONE
    assert (await get(session, Plan, plan_id)).status == PlanStatus.APPROVED

    # The last milestone finishes with the goal: only the goal's demo, no milestone demo.
    task = await get(session, Task, last_id)
    task.status = TaskStatus.DONE
    await commit(session)
    await ticks(p, 3)
    session.expire_all()
    kinds = (await session.scalars(select(Demo.kind).order_by(Demo.id))).all()
    assert kinds == ["milestone", "goal"]
    assert (await get(session, Milestone, m2_id)).status == MilestoneStatus.DONE


async def test_milestone_demo_runs_its_own_smoke_for_screenshots(
    client, session, project_id, dev_id, fake_shots
):
    cfg = await get_setting(session, "smoke")
    await set_setting(session, "smoke", {**cfg, "enabled": True})
    project = await session.get(Project, project_id)
    project.config = {"smoke": {"apps": [WEB_APP]}}
    plan_id = await make_plan(session, project_id, dev_id, statuses=())
    m1 = Milestone(project_id=project_id, title="Page")
    session.add(m1)
    await session.flush()
    await add_task(session, project_id, dev_id, plan_id, 1, TaskStatus.DONE, m1.id)
    await add_task(session, project_id, dev_id, plan_id, 2, TaskStatus.BACKLOG)
    await commit(session)

    await ticks(DemoProvider(), 2)
    demo = await only_demo(session)
    assert demo.status == DemoStatus.READY and demo.results["smoke"] == "web: ok (1 probes)"
    assert demo.capture["screenshots"][0]["file"] == "web-1.png"
    assert Path(demo.capture["dir"]) == demos.demo_dir(demo.id)


# --- feedback ------------------------------------------------------------------------------------


async def ready_goal_demo(session, project_id, dev_id, provider, **plan_kw) -> Demo:
    await make_plan(session, project_id, dev_id, **plan_kw)
    await ticks(provider)
    return await only_demo(session)


async def test_feedback_becomes_follow_up_tasks_in_a_new_goal_round(
    client, session, project_id, dev_id
):
    p = DemoProvider()
    demo = await ready_goal_demo(session, project_id, dev_id, p)
    r = await client.post(f"/api/demos/{demo.id}/feedback", json={"text": "Make the button bigger"})
    assert r.status_code == 200 and r.json()["feedback_state"] == "queued"
    again = await client.post(f"/api/demos/{demo.id}/feedback", json={"text": "more"})
    assert again.status_code == 422  # still being processed

    await tick(p)
    demo = await get(session, Demo, demo.id)
    assert demo.feedback_state == "done"
    req = p.feedback_requests[0]
    assert "My feedback:\nMake the button bigger" in req.prompt and req.tools == []
    assert req.model == "claude-sonnet-5-5" or req.model.startswith("claude-")
    assert req.max_output_tokens == 8000  # the CTO agent's own limit (no 1500 cap)
    task = await session.get(Task, demo.feedback_result["task_ids"][0])
    assert task.title == "Bigger play button" and task.plan_id == demo.plan_id and task.scheduled
    plan = await get(session, Plan, demo.plan_id)
    assert plan.rounds == 1 and plan.status == PlanStatus.APPROVED  # the goal loop reopens
    types = (await session.scalars(select(Event.type))).all()
    assert "demo.feedback" in types and "demo.feedback_tasks" in types


async def test_feedback_tasks_with_a_made_up_milestone_still_become_tasks(
    client, session, project_id, dev_id
):
    p = DemoProvider(feedback_tasks=[_follow_up_task(milestone="human-voice")])
    demo = await ready_goal_demo(session, project_id, dev_id, p)
    await client.post(f"/api/demos/{demo.id}/feedback", json={"text": "Sound human"})
    await tick(p)
    demo = await get(session, Demo, demo.id)
    assert demo.feedback_state == "done", demo.feedback_result
    task = await session.get(Task, demo.feedback_result["task_ids"][0])
    assert task.milestone_id is None
    prompt = p.feedback_requests[0].prompt
    assert "Agents you can assign" in prompt and "- frontend_dev:" in prompt
    assert "- researcher:" not in prompt  # disabled


async def test_feedback_counts_against_max_goal_rounds(client, session, project_id, dev_id):
    p = DemoProvider()
    demo = await ready_goal_demo(session, project_id, dev_id, p, rounds=2)
    await client.post(f"/api/demos/{demo.id}/feedback", json={"text": "Add dark mode"})
    await tick(p)
    demo = await get(session, Demo, demo.id)
    assert demo.feedback_state == "rejected" and "max_goal_rounds" in demo.feedback_result["error"]
    assert p.feedback_requests == []  # no tokens spent


async def test_empty_feedback_means_continue_without_a_cto_run(client, session, project_id, dev_id):
    p = DemoProvider()
    demo = await ready_goal_demo(session, project_id, dev_id, p)
    out = (await client.post(f"/api/demos/{demo.id}/feedback", json={"text": "  "})).json()
    assert out["feedback_state"] == "done" and out["feedback_result"]["task_ids"] == []
    await tick(p)
    assert p.feedback_requests == []


async def test_pause_after_demo_waits_for_my_feedback(client, session, project_id, dev_id):
    project = await session.get(Project, project_id)
    project.config = {"demo": {"pause_after_demo": True}}
    await commit(session)
    p = DemoProvider()
    demo_id = (await ready_goal_demo(session, project_id, dev_id, p)).id
    assert (await get(session, Project, project_id)).status == ProjectStatus.PAUSED

    await client.post(f"/api/demos/{demo_id}/feedback", json={"text": "Bigger button"})
    assert (await get(session, Project, project_id)).status == ProjectStatus.ACTIVE
    await tick(p)
    assert (await get(session, Demo, demo_id)).feedback_state == "done"


async def test_pause_after_demo_is_off_by_default(client, session, project_id, dev_id):
    await ready_goal_demo(session, project_id, dev_id, DemoProvider())
    assert (await get(session, Project, project_id)).status == ProjectStatus.ACTIVE


async def test_regenerate_summary_and_screenshots(client, session, project_id, dev_id, fake_shots):
    p = DemoProvider(summary_outcome=Outcome.PROVIDER_ERROR)
    demo = await ready_goal_demo(session, project_id, dev_id, p)
    demo_id = demo.id
    assert demo.summary is None and demo.summary_error
    await client.post(f"/api/demos/{demo_id}/seen")

    r = await client.post(f"/api/demos/{demo_id}/regenerate", json={})
    assert r.status_code == 200 and r.json()["status"] == "building"
    assert r.json()["summary_error"] is None
    again = await client.post(f"/api/demos/{demo_id}/regenerate", json={})
    assert again.status_code == 409  # still being prepared
    p.summary_outcome = Outcome.SUCCEEDED
    await tick(p)
    d = await get(session, Demo, demo_id)
    assert d.status == DemoStatus.READY and d.summary == GEORGIAN.strip() and d.seen_at is None
    assert fake_shots == []  # summary only: the app was not started

    # with screenshots: the app from main again, then a new summary
    cfg = await get_setting(session, "smoke")
    await set_setting(session, "smoke", {**cfg, "enabled": True})
    project = await session.get(Project, project_id)
    project.config = {"smoke": {"apps": [WEB_APP]}, "demo": {"pause_after_demo": True}}
    await commit(session)
    r = await client.post(f"/api/demos/{demo_id}/regenerate", json={"screenshots": True})
    assert r.json()["status"] == "smoke"
    await tick(p)
    d = await get(session, Demo, demo_id)
    assert d.status == DemoStatus.READY and d.capture["screenshots"][0]["file"] == "web-1.png"
    assert len(p.summary_requests) == 3
    # a regenerated demo does not pause the project again
    assert (await get(session, Project, project_id)).status == ProjectStatus.ACTIVE
    types = (await session.scalars(select(Event.type))).all()
    assert types.count("demo.regenerate_requested") == 2


# --- live preview --------------------------------------------------------------------------------


@dataclass
class FakePreviews:
    started: list[str] = field(default_factory=list)
    stopped: list[str] = field(default_factory=list)
    fail: bool = False

    async def start(self, repo, slug, branch, name, config):
        self.started.append(name)
        if self.fail:
            raise preview.PreviewError("web: exited with code 1\nModuleNotFoundError: x")
        return preview.Preview(repo=repo, checkout=Path(repo) / name, url="http://127.0.0.1:5555/")

    async def stop(self, p):
        self.stopped.append(p.checkout.name)


async def _ready_demo(session, project_id) -> Demo:
    demo = Demo(
        project_id=project_id, kind="goal", title="Reader", status=DemoStatus.READY,
        capture={}, results={}, preview={},
    )  # fmt: skip
    session.add(demo)
    await commit(session)
    return demo


async def test_preview_starts_stops_and_expires(client, session, project_id):
    demo = await _ready_demo(session, project_id)
    fake = FakePreviews()
    pv = Previews(get_sessionmaker(), start=fake.start, stop=fake.stop)

    r = await client.post(f"/api/demos/{demo.id}/preview")
    assert r.json()["preview"]["state"] == "requested"
    await pv.reconcile()
    await asyncio.gather(*pv.starting.values())
    d = await get(session, Demo, demo.id)
    assert d.preview["state"] == "running" and d.preview["url"] == "http://127.0.0.1:5555/"
    expires = datetime.fromisoformat(d.preview["expires_at"])
    assert timedelta(minutes=29) < expires - datetime.now(UTC) <= timedelta(minutes=30)
    assert fake.started == [f"preview-{demo.id}"]
    await client.post(f"/api/demos/{demo.id}/preview")  # already running: no second start
    await pv.reconcile()
    assert fake.started == [f"preview-{demo.id}"]

    await client.post(f"/api/demos/{demo.id}/preview/stop")
    await pv.reconcile()
    d = await get(session, Demo, demo.id)
    assert d.preview["state"] == "stopped" and fake.stopped == [f"preview-{demo.id}"]

    # auto-stop after the time limit
    await client.post(f"/api/demos/{demo.id}/preview")
    await pv.reconcile()
    await asyncio.gather(*pv.starting.values())
    d = await get(session, Demo, demo.id)
    d.preview = {**d.preview, "expires_at": (datetime.now(UTC) - timedelta(seconds=1)).isoformat()}
    await commit(session)
    await pv.reconcile()
    d = await get(session, Demo, demo.id)
    assert d.preview["state"] == "stopped" and "time limit" in d.preview["stopped_reason"]
    assert len(fake.stopped) == 2


async def test_preview_failure_is_shown_and_restart_marks_stale_previews(
    client, session, project_id
):
    demo = await _ready_demo(session, project_id)
    fake = FakePreviews(fail=True)
    pv = Previews(get_sessionmaker(), start=fake.start, stop=fake.stop)
    await client.post(f"/api/demos/{demo.id}/preview")
    await pv.reconcile()
    await asyncio.gather(*pv.starting.values())
    d = await get(session, Demo, demo.id)
    assert d.preview["state"] == "failed" and "ModuleNotFoundError" in d.preview["error"]

    d.preview = {"state": "running", "url": "http://127.0.0.1:1/"}
    await commit(session)
    await Previews(get_sessionmaker(), start=fake.start, stop=fake.stop).startup()
    d = await get(session, Demo, demo.id)
    assert d.preview["state"] == "stopped" and d.preview["stopped_reason"] == "worker restarted"


async def test_worker_shutdown_stops_previews(client, session, project_id):
    demo = await _ready_demo(session, project_id)
    fake = FakePreviews()
    w = Worker(lambda: DemoProvider(), get_sessionmaker())
    w.previews = Previews(get_sessionmaker(), start=fake.start, stop=fake.stop)
    await client.post(f"/api/demos/{demo.id}/preview")
    await client.post("/api/worker/pause", json={"reason": "my pause"})
    await w.tick()  # previews run even while the worker is paused
    await asyncio.gather(*w.previews.starting.values())
    assert (await get(session, Demo, demo.id)).preview["state"] == "running"
    await w.shutdown()
    d = await get(session, Demo, demo.id)
    assert d.preview["state"] == "stopped" and fake.stopped == [f"preview-{demo.id}"]


async def test_real_preview_serves_the_main_branch(git_repo):
    (git_repo / "index.html").write_text("<h1>reader</h1>")
    from app.core.proc import run_cmd

    await run_cmd(["git", "add", "."], cwd=git_repo)
    await run_cmd(["git", "commit", "-m", "page"], cwd=git_repo)
    config = {"smoke": {"apps": [WEB_APP]}}
    p = await preview.start(str(git_repo), "reader", "main", "preview-1", config, 30)
    try:
        import httpx

        assert p.url.startswith("http://127.0.0.1:") and p.url.endswith("/")
        async with httpx.AsyncClient() as c:
            assert "reader" in (await c.get(p.url + "index.html")).text
    finally:
        await preview.stop(p)
    assert not p.checkout.exists()


async def test_demos_setting_is_validated(client):
    r = await client.put("/api/settings/demos", json={"preview_minutes": 0})
    assert r.status_code == 422 and "demos.preview_minutes" in r.text
