"""`portal-test`: specific tests only, last 40 lines, the runner's exit code."""

import subprocess
import sys
from pathlib import Path

from app.core import dev_tools, portal_test


def _project(tmp_path: Path) -> Path:
    (tmp_path / "tests").mkdir()
    lines = [f"def test_{i}():\n    print('line {i}')\n    assert {i} != 3\n" for i in range(5)]
    (tmp_path / "tests" / "test_x.py").write_text("\n".join(lines))
    (tmp_path / "web.test.ts").write_text("")
    (tmp_path / "notes.txt").write_text("")
    return tmp_path


def test_selectors_must_be_test_files_or_tests(tmp_path):
    cwd = _project(tmp_path)
    assert portal_test.check(["tests/test_x.py::test_1"], cwd) == (None, "python")
    assert portal_test.check(["web.test.ts"], cwd) == (None, "js")
    assert "at least one" in portal_test.check(["-q"], cwd)[0]  # whole suite
    assert "directory" in portal_test.check(["tests"], cwd)[0]
    assert "not a test file" in portal_test.check(["notes.txt"], cwd)[0]
    assert "not a test file" in portal_test.check(["missing.py"], cwd)[0]
    assert "separately" in portal_test.check(["tests/test_x.py", "web.test.ts"], cwd)[0]


def test_output_keeps_the_last_40_lines():
    text = "\n".join(f"l{i}" for i in range(100))
    out = portal_test.tail(text).splitlines()
    assert out[0] == "… (60 earlier lines hidden)" and out[1:] == [f"l{i}" for i in range(60, 100)]
    assert portal_test.tail("a\nb") == "a\nb"


def test_runs_pytest_for_one_test_and_passes_the_exit_code(tmp_path):
    cwd = _project(tmp_path)
    script = str(dev_tools.WRAPPER)
    ok = subprocess.run(
        [sys.executable, script, "tests/test_x.py::test_1"], cwd=cwd, capture_output=True, text=True
    )
    assert ok.returncode == 0 and "1 passed" in ok.stdout
    bad = subprocess.run(
        [sys.executable, script, "tests/test_x.py", "-p", "no:asyncio"],
        cwd=cwd,
        capture_output=True,
        text=True,
    )
    assert bad.returncode == 1 and "1 failed" in bad.stdout
    refused = subprocess.run(
        [sys.executable, script, "tests"], cwd=cwd, capture_output=True, text=True
    )
    assert refused.returncode == 2 and "directory" in refused.stdout


def test_launchers_are_written_once(tmp_path):
    bin_dir = dev_tools.install_wrapper(tmp_path / "bin")
    sh = (bin_dir / "portal-test").read_text(encoding="utf-8")
    assert sh.startswith("#!/bin/sh\nexec ") and "portal_test.py" in sh
    assert "portal_test.py" in (bin_dir / "portal-test.cmd").read_text(encoding="utf-8")
    mtime = (bin_dir / "portal-test").stat().st_mtime_ns
    dev_tools.install_wrapper(bin_dir)
    assert (bin_dir / "portal-test").stat().st_mtime_ns == mtime


def test_sync_installs_changed_dependencies_first(tmp_path, monkeypatch):
    from app.core import env_sync, envs

    calls = []

    async def fake_prepare(root, project, worktree, tools):
        calls.append((root, project, worktree, tools))
        return envs.Env(root=root / project, installed=["python"])

    monkeypatch.setattr(envs, "prepare", fake_prepare)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("PORTAL_ENV_ROOT", str(tmp_path / "envs"))
    monkeypatch.setenv("PORTAL_PROJECT", "shop")
    monkeypatch.setenv("PORTAL_ENV_TOOLS", "pytest,ruff")
    assert env_sync.main() == 0
    assert calls == [(tmp_path / "envs", "shop", tmp_path, {"pytest", "ruff"})]
    monkeypatch.delenv("PORTAL_PROJECT")
    assert env_sync.main() == 0 and len(calls) == 1  # outside a portal run: nothing to do


def test_failed_install_stops_the_tests(tmp_path):
    cwd = _project(tmp_path)
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("")
    env = {**__import__("os").environ, "PORTAL_ENV_ROOT": str(blocker), "PORTAL_PROJECT": "p"}
    r = subprocess.run(
        [sys.executable, str(dev_tools.WRAPPER), "tests/test_x.py::test_1"],
        cwd=cwd, capture_output=True, text=True, env=env, check=False,
    )  # fmt: skip
    assert r.returncode == 3, r.stdout + r.stderr
    assert "installing dependencies failed" in r.stdout and "tests not run" in r.stdout
