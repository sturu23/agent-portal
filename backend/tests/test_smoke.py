"""Smoke check: app detection, starting real apps, probing, fix tasks."""

import json
import socket
import sys
from pathlib import Path

import pytest

from app.core import envs, smoke

ENV = envs.Env(root=Path("."), vars={}, python=Path(sys.executable))
CFG = {"startup_timeout_s": 30, "probe_timeout_s": 10, "max_probes": 25}

FASTAPI_APP = """
from fastapi import FastAPI

app = FastAPI()


@app.get("/ok")
def ok():
    return {"ok": True}


@app.get("/boom")
def boom():
    raise RuntimeError("broken route")


@app.get("/items/{item_id}")
def item(item_id: int):
    raise RuntimeError("path routes are not probed")
"""


def write(root: Path, rel: str, text: str = "") -> Path:
    p = root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def port_open(port: int) -> bool:
    with socket.socket() as s:
        s.settimeout(0.5)
        return s.connect_ex((smoke.HOST, port)) == 0


# --- detection ---------------------------------------------------------------------------


def test_detects_fastapi_module_and_needs_uvicorn(tmp_path):
    write(tmp_path, "requirements.txt", "fastapi\n")
    write(tmp_path, "app/__init__.py")
    write(tmp_path, "app/main.py", "from fastapi import FastAPI\napi: FastAPI = FastAPI()\n")
    write(tmp_path, "tests/test_x.py", "app = FastAPI()\n")  # tests are skipped
    apps, tools = smoke.detect(tmp_path, {})
    assert [a.name for a in apps] == ["backend"] and tools == {"uvicorn"}
    assert apps[0].args[1:4] == ["-m", "uvicorn", "app.main:api"]
    assert apps[0].ready_path == "/openapi.json" and apps[0].probes is None


def test_fastapi_under_src_uses_the_package_path(tmp_path):
    write(tmp_path, "pyproject.toml", '[project]\nname="x"\ndependencies=["fastapi","uvicorn"]\n')
    write(tmp_path, "src/shop/web.py", "app = FastAPI(title='x')\n")
    apps, tools = smoke.detect(tmp_path, {})
    assert apps[0].args[3] == "shop.web:app" and tools == set()
    assert str(tmp_path / "src") in apps[0].env["PYTHONPATH"]


def test_detects_next_pages_without_dynamic_routes(tmp_path):
    write(
        tmp_path,
        "package.json",
        json.dumps({"scripts": {"dev": "next dev"}, "dependencies": {"next": "16"}}),
    )
    for rel in (
        "src/app/page.tsx",
        "src/app/items/page.tsx",
        "src/app/items/[id]/page.tsx",
        "src/app/(shop)/about/page.tsx",
        "src/app/_private/page.tsx",
        "src/app/layout.tsx",
    ):
        write(tmp_path, rel)
    apps, _ = smoke.detect(tmp_path, {})
    assert apps[0].kind == "frontend" and apps[0].probes == ["/", "/about", "/items"]
    assert apps[0].args[-4:] == ["-p", "{port}", "-H", "127.0.0.1"]


def test_nothing_to_run_without_a_dev_script_or_app(tmp_path):
    write(tmp_path, "package.json", json.dumps({"dependencies": {"next": "16"}}))
    write(tmp_path, "lib/util.py", "x = 1\n")
    assert smoke.detect(tmp_path, {}) == ([], set())


def test_project_config_overrides_detection(tmp_path):
    cfg = {
        "smoke": {"apps": [{"name": "api", "cmd": "python -m x --port {port}", "probes": ["/h"]}]}
    }
    apps, tools = smoke.detect(tmp_path, cfg)
    assert apps[0].name == "api" and apps[0].args[0] == "{python}" and apps[0].probes == ["/h"]
    outside = {"smoke": {"apps": [{"cmd": "python x", "cwd": ".."}]}}
    assert smoke.detect(tmp_path, outside)[0] == []


def test_enabled_per_project_over_global():
    assert smoke.enabled({}, {"enabled": True}) and not smoke.enabled({}, {"enabled": False})
    assert not smoke.enabled({"smoke": {"enabled": False}}, {"enabled": True})
    assert smoke.enabled({"smoke": {"enabled": True}}, {"enabled": False})


# --- running real apps -------------------------------------------------------------------


async def test_runs_a_fastapi_app_probes_get_routes_and_stops_it(tmp_path):
    write(tmp_path, "requirements.txt", "fastapi\nuvicorn\n")
    write(tmp_path, "main.py", FASTAPI_APP)
    apps, _ = smoke.detect(tmp_path, {})
    assert apps[0].args[3] == "main:app"
    report = await smoke.run(apps, ENV, CFG)

    res = report.apps[0]
    assert res.started and not res.ok and not report.passed
    by_path = {p.path: p for p in res.probes}
    assert set(by_path) == {"/boom", "/ok", "/openapi.json"} or set(by_path) >= {"/boom", "/ok"}
    assert by_path["/ok"].ok and not by_path["/boom"].ok and by_path["/boom"].status == 500
    assert "{item_id}" not in " ".join(by_path)
    assert "/boom → 500" in report.text() and "FAILED" in report.text()
    assert res.log_tail  # the server log is kept for the fix task


async def test_passing_app_and_a_server_that_never_starts(tmp_path):
    write(tmp_path, "index.html", "<h1>hi</h1>")
    ok = {
        "name": "web",
        "kind": "frontend",
        "cmd": "python -m http.server {port} --bind 127.0.0.1",
        "probes": ["/"],
    }
    dead = {"name": "api", "cmd": "python -c \"import sys; print('bad config'); sys.exit(3)\""}
    apps, _ = smoke.detect(tmp_path, {"smoke": {"apps": [ok, dead]}})
    report = await smoke.run(apps, ENV, CFG)

    web, api = report.apps
    assert web.ok and web.probes[0].status == 200
    assert not api.started and "exited with code 3" in api.error and "bad config" in api.log_tail
    assert report.text().splitlines()[0] == "web: ok (1 probes)"
    assert "api: did not start" in report.text()


async def test_frontend_error_pages_fail_the_probe(tmp_path):
    write(tmp_path, "index.html", "<html>Internal Server Error</html>")
    app = {
        "kind": "frontend",
        "cmd": "python -m http.server {port} --bind 127.0.0.1",
        "probes": ["/"],
    }
    apps, _ = smoke.detect(tmp_path, {"smoke": {"apps": [app]}})
    report = await smoke.run(apps, ENV, CFG)
    assert report.apps[0].probes[0].note == "error page" and not report.passed


async def test_startup_timeout_kills_the_process(tmp_path):
    app = {"cmd": 'python -c "import time; time.sleep(60)"'}
    apps, _ = smoke.detect(tmp_path, {"smoke": {"apps": [app]}})
    report = await smoke.run(apps, ENV, {**CFG, "startup_timeout_s": 2})
    assert not report.apps[0].started and "no answer after 2s" in report.apps[0].error


# --- fix tasks -------------------------------------------------------------------------------


def test_fix_tasks_one_per_failing_app_with_the_right_agent(tmp_path):
    backend = smoke.App("backend", "backend", tmp_path, ["{python}", "-m", "uvicorn"])
    front = smoke.App("frontend", "frontend", tmp_path, ["npm"])
    fine = smoke.App("other", "backend", tmp_path, ["x"])
    report = smoke.SmokeReport(
        [
            smoke.AppResult(
                backend, True, [smoke.ProbeResult("/boom", 500, False)], log_tail="Traceback"
            ),
            smoke.AppResult(front, False, error="exited with code 1", log_tail="Module not found"),
            smoke.AppResult(fine, True, [smoke.ProbeResult("/", 200, True)]),
        ]
    )
    tasks = smoke.fix_tasks(report, 1, {"backend_dev", "frontend_dev", "qa"})
    assert [(t["agent"], t["key"]) for t in tasks] == [
        ("backend_dev", "x1"),
        ("frontend_dev", "x2"),
    ]
    assert "GET /boom → 500" in tasks[0]["description"] and "Traceback" in tasks[0]["description"]
    assert "did not start" in tasks[1]["description"] and "(round 1)" in tasks[1]["title"]
    assert smoke.fix_tasks(smoke.SmokeReport([smoke.AppResult(backend, True, [])]), 1, {"qa"}) == []
    assert (
        not smoke.SmokeReport(skipped="no app").ran
        and "not run" in smoke.SmokeReport(skipped="no app").text()
    )


@pytest.mark.parametrize(
    "bad", [{"startup_timeout_s": 0}, {"max_probes": "5"}, {"probe_timeout_s": 9999}]
)
async def test_smoke_setting_is_validated(client, bad):
    ok = {"enabled": True, "startup_timeout_s": 60, "probe_timeout_s": 10, "max_probes": 10}
    assert (await client.put("/api/settings/smoke", json=ok)).status_code == 200
    assert (await client.put("/api/settings/smoke", json={**ok, **bad})).status_code == 422
