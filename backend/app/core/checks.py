"""Automated checks after every developer run: plain shell commands, no LLM (spec 9.1).

Detected per project (override with `project.config["checks"]`):
- Python folders (pyproject.toml / requirements*.txt):
  ruff if configured, pytest if the project uses it.
- package.json folders: the `lint`, `typecheck` / `type-check` and `test` scripts.

"Nothing to run" counts as passed (pytest exit 5, "no tests found", no lint config…).
On failure only the trimmed output goes back to the developer.
"""

import hashlib
import json
import os
import re
import shlex
import shutil
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.core import envs
from app.core.proc import run_cmd

PYTHON = "{python}"  # replaced by the project venv's python at run time
NPM_DEFAULT_TEST = "no test specified"
NODE_SCRIPTS = ("lint", "typecheck", "type-check", "test")
PYTEST_NO_TESTS = 5
EMPTY_OUTPUT = re.compile(
    r"no tests ran|collected 0 items|no tests? found|no test files found|"
    r"no files matching|no inputs were found|no python files found",
    re.I,
)
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
OUTPUT_LINES = 80
OUTPUT_CHARS = 4000
CHECK_TIMEOUT_S = 900


@dataclass
class Check:
    name: str
    args: list[str]
    cwd: Path
    env: dict[str, str] = field(default_factory=dict)


@dataclass
class CheckResult:
    name: str
    passed: bool
    code: int
    note: str = ""  # e.g. "no tests" when an empty run counted as passed
    output: str = ""  # trimmed, only for failures


@dataclass
class Report:
    results: list[CheckResult]

    @property
    def passed(self) -> bool:
        return all(r.passed for r in self.results)

    def summary(self) -> str:
        if not self.results:
            return "no checks configured or detected"
        return ", ".join(
            f"{r.name}: {'ok' if r.passed else 'FAILED'}" + (f" ({r.note})" if r.note else "")
            for r in self.results
        )

    def failure_text(self) -> str:
        return "\n\n".join(
            f"$ {r.name} (exit {r.code})\n{r.output}" for r in self.results if not r.passed
        )


def trim(text: str) -> str:
    lines = [ln.rstrip() for ln in ANSI.sub("", text).splitlines() if ln.strip()]
    out = "\n".join(lines[-OUTPUT_LINES:])
    return out[-OUTPUT_CHARS:]


def error_hash(text: str) -> str:
    """Same error twice in a row is detected on this (numbers/timings ignored)."""
    return hashlib.sha256(re.sub(r"\d+(\.\d+)?", "#", text).encode()).hexdigest()


def _rel(worktree: Path, d: Path) -> str:
    return d.relative_to(worktree).as_posix() or "."


def _pyproject(d: Path) -> dict[str, Any]:
    try:
        return tomllib.loads((d / "pyproject.toml").read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError):
        return {}


def _python_checks(worktree: Path, d: Path) -> tuple[list[Check], set[str]]:
    checks, tools = [], set()
    names = envs.requirement_names(d)
    tool_cfg = _pyproject(d).get("tool") or {}
    pypath = str(d) + (f";{d / 'src'}" if (d / "src").is_dir() else "")
    env = {"PYTHONPATH": pypath.replace(";", os.pathsep)}
    where = _rel(worktree, d)

    if "ruff" in tool_cfg or any(
        (p / n).is_file() for p in {d, worktree} for n in ("ruff.toml", ".ruff.toml")
    ):
        checks.append(Check(f"ruff ({where})", [PYTHON, "-m", "ruff", "check", "."], d, env))
        if "ruff" not in names:
            tools.add("ruff")
    uses_pytest = (
        "pytest" in names
        or "pytest" in tool_cfg
        or (d / "pytest.ini").is_file()
        or (d / "conftest.py").is_file()
        or (d / "tests").is_dir()
    )
    if uses_pytest:
        args = [PYTHON, "-m", "pytest", "-q", "-x", "--tb=short", "-p", "no:cacheprovider"]
        checks.append(Check(f"pytest ({where})", args, d, env))
        if "pytest" not in names:
            tools.add("pytest")
    return checks, tools


def _node_checks(worktree: Path, d: Path) -> list[Check]:
    try:
        scripts = json.loads((d / "package.json").read_text(encoding="utf-8")).get("scripts") or {}
    except (OSError, json.JSONDecodeError):
        return []
    npm = shutil.which("npm") or "npm"
    out = []
    for s in NODE_SCRIPTS:
        cmd = scripts.get(s)
        if not cmd or (s == "test" and NPM_DEFAULT_TEST in cmd):
            continue
        if s == "type-check" and "typecheck" in scripts:
            continue
        out.append(Check(f"npm run {s} ({_rel(worktree, d)})", [npm, "run", s], d, {"CI": "true"}))
    return out


def detect(worktree: Path) -> tuple[list[Check], set[str]]:
    """Checks for this worktree and the Python tools they need installed."""
    checks: list[Check] = []
    tools: set[str] = set()
    for d in envs.python_dirs(worktree):
        c, t = _python_checks(worktree, d)
        checks += c
        tools |= t
    for d in envs.package_dirs(worktree, "package.json"):
        checks += _node_checks(worktree, d)
    return checks, tools


def from_config(worktree: Path, items: list[dict[str, Any]]) -> list[Check]:
    """`project.config["checks"]`: [{"name", "cmd" (string or list), "cwd" (relative)}]."""
    out = []
    for i, item in enumerate(items):
        cmd = item.get("cmd")
        args = shlex.split(cmd, posix=True) if isinstance(cmd, str) else list(cmd or [])
        if not args:
            continue
        if args[0] == "python":
            args[0] = PYTHON
        else:
            args[0] = shutil.which(args[0]) or args[0]
        cwd = (worktree / str(item.get("cwd") or ".")).resolve()
        if worktree.resolve() not in (cwd, *cwd.parents):
            continue  # a cwd outside the worktree is ignored
        out.append(Check(str(item.get("name") or f"check {i + 1}"), args, cwd))
    return out


def plan(worktree: Path, config: dict[str, Any]) -> tuple[list[Check], set[str]]:
    custom = config.get("checks")
    if isinstance(custom, list):
        return from_config(worktree, custom), set()
    return detect(worktree)


async def run(checks: list[Check], env: envs.Env, timeout_s: int = CHECK_TIMEOUT_S) -> Report:
    """Run every check (no early stop: the developer gets all failures at once)."""
    results = []
    for c in checks:
        python = str(env.python) if env.python else sys.executable  # no venv: portal's python
        args = [python if a == PYTHON else a for a in c.args]
        r = await run_cmd(
            args, cwd=c.cwd, limit_s=timeout_s, env={**os.environ, **env.vars, **c.env}
        )
        text = f"{r.out}\n{r.err}"
        if r.code == 0:
            results.append(CheckResult(c.name, True, 0))
        elif r.timed_out:
            results.append(
                CheckResult(c.name, False, r.code, output=f"timed out after {timeout_s}s")
            )
        elif (r.code == PYTEST_NO_TESTS and "pytest" in c.name) or EMPTY_OUTPUT.search(text):
            results.append(CheckResult(c.name, True, r.code, note="nothing to run"))
        else:
            results.append(CheckResult(c.name, False, r.code, output=trim(text)))
    return Report(results)
