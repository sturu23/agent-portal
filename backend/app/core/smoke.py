"""End-to-end smoke check (autonomy 3): start the finished app, hit its main routes.

No LLM, no tokens. The worker makes a throwaway checkout of the default branch, prepares the
project environment (same as the checks), starts each detected app on a free 127.0.0.1
port, probes its routes and kills it again. Detected automatically:

- FastAPI (`app = FastAPI(...)`): `python -m uvicorn module:app`; probes = every GET route of
  its `/openapi.json` without path parameters (not a 5xx).
- Next.js / Vite (`package.json` with `next` / `vite` and a `dev` script): `npm run dev`;
  probes = the static pages found in `app/**/page.*` or `pages/` (status < 400, no error page).

Override per project in `project.config["smoke"]`:
`{"enabled": false}` or `{"apps": [{"name", "cmd" (use {port}), "cwd", "kind":
"backend"|"frontend", "ready_path", "probes": ["/", ...], "env": {}}]}`.
"""

import asyncio
import contextlib
import json
import os
import re
import shlex
import shutil
import socket
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx

from app.core import envs
from app.core.checks import PYTHON
from app.core.proc import EOF, StreamProc

HOST = "127.0.0.1"
FASTAPI_RE = re.compile(r"^(\w+)\s*(?::[^=\n]+)?=\s*FastAPI\(", re.M)
SKIP_DIRS = envs.SKIP_DIRS | {"tests", "test", "docs", "alembic", "migrations"}
MAX_PY_FILES = 400
MAX_PY_BYTES = 200_000
PAGE_EXTS = (".tsx", ".jsx", ".ts", ".js")
LOG_LINES = 25
ERROR_MARKERS = (
    "Application error: a server-side exception",
    "Internal Server Error",
    "Unhandled Runtime Error",
    "nextjs__container_errors",
    "__next_error__",
)
BACKEND, FRONTEND = "backend", "frontend"


@dataclass
class App:
    name: str
    kind: str  # backend | frontend
    cwd: Path
    args: list[str]  # {port} and the checks' {python} placeholder are replaced
    env: dict[str, str] = field(default_factory=dict)
    probes: list[str] | None = None  # None: discover (backend: openapi.json)
    ready_path: str = "/"


@dataclass
class ProbeResult:
    path: str
    status: int | None
    ok: bool
    note: str = ""


@dataclass
class AppResult:
    app: App
    started: bool
    probes: list[ProbeResult] = field(default_factory=list)
    error: str = ""
    log_tail: str = ""

    @property
    def ok(self) -> bool:
        return self.started and all(p.ok for p in self.probes)

    def failures(self) -> list[ProbeResult]:
        return [p for p in self.probes if not p.ok]

    def line(self) -> str:
        if not self.started:
            return f"{self.app.name}: did not start ({self.error[:160]})"
        if self.ok:
            return f"{self.app.name}: ok ({len(self.probes)} probes)"
        bad = "; ".join(
            f"{p.path} → {p.status or 'no response'} {p.note}".strip() for p in self.failures()[:6]
        )
        return f"{self.app.name}: FAILED {len(self.failures())}/{len(self.probes)}: {bad}"


@dataclass
class SmokeReport:
    apps: list[AppResult] = field(default_factory=list)
    skipped: str = ""  # why nothing ran (no app found, environment error, ...)

    @property
    def ran(self) -> bool:
        return bool(self.apps)

    @property
    def passed(self) -> bool:
        return all(a.ok for a in self.apps)

    def text(self, limit: int = 900) -> str:
        if not self.apps:
            return f"not run: {self.skipped}" if self.skipped else ""
        return "\n".join(a.line() for a in self.apps)[:limit]


# --- Detection ------------------------------------------------------------------------------


def _python_files(d: Path) -> list[Path]:
    out: list[Path] = []
    for root, dirs, files in os.walk(d):
        dirs[:] = [x for x in dirs if x not in SKIP_DIRS and not x.startswith(".")]
        for f in files:
            if f.endswith(".py"):
                out.append(Path(root) / f)
                if len(out) >= MAX_PY_FILES:
                    return out
    return out


def _fastapi_app(d: Path) -> tuple[str, str] | None:
    """(module, variable) of the first `x = FastAPI(...)` under `d`, preferring shallow files."""
    for f in sorted(_python_files(d), key=lambda p: (len(p.relative_to(d).parts), str(p))):
        try:
            if f.stat().st_size > MAX_PY_BYTES:
                continue
            m = FASTAPI_RE.search(f.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            continue
        if m:
            base = d / "src" if (d / "src") in f.parents else d
            parts = list(f.relative_to(base).with_suffix("").parts)
            if parts[-1] == "__init__":
                parts.pop()
            if parts:
                return ".".join(parts), m.group(1)
    return None


def _next_routes(d: Path, limit: int) -> list[str]:
    routes: set[str] = set()

    def add(parts: list[str]) -> None:
        keep = [p for p in parts if not (p.startswith("(") and p.endswith(")"))]
        if any(p.startswith(("[", "@", "_")) for p in keep):
            return  # dynamic, parallel or private segments are not probed
        routes.add("/" + "/".join(keep))

    for base in (d / "src" / "app", d / "app"):
        if base.is_dir():
            for f in base.rglob("page.*"):
                if f.suffix in PAGE_EXTS:
                    add(list(f.parent.relative_to(base).parts))
    for base in (d / "src" / "pages", d / "pages"):
        if base.is_dir():
            for f in base.rglob("*"):
                rel = f.relative_to(base).with_suffix("").parts
                if (
                    f.suffix in PAGE_EXTS
                    and rel
                    and not rel[-1].startswith("_")
                    and rel[0] != "api"
                ):
                    add([p for p in rel if p != "index"])
    return sorted(routes, key=lambda r: (r.count("/"), r))[:limit] or ["/"]


def _node_app(worktree: Path, d: Path, max_probes: int) -> App | None:
    try:
        pkg = json.loads((d / "package.json").read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    deps = {**(pkg.get("dependencies") or {}), **(pkg.get("devDependencies") or {})}
    if "dev" not in (pkg.get("scripts") or {}):
        return None
    npm = shutil.which("npm") or "npm"
    rel = d.relative_to(worktree).as_posix()
    name = FRONTEND if rel == "." else f"{FRONTEND} ({rel})"
    if "next" in deps:
        args = [npm, "run", "dev", "--", "-p", "{port}", "-H", HOST]
        return App(
            name, FRONTEND, d, args, {"NEXT_TELEMETRY_DISABLED": "1"}, _next_routes(d, max_probes)
        )
    if "vite" in deps:
        args = [npm, "run", "dev", "--", "--port", "{port}", "--host", HOST, "--strictPort"]
        return App(name, FRONTEND, d, args, {}, ["/"])
    return None


def from_config(worktree: Path, items: list[dict[str, Any]]) -> list[App]:
    apps = []
    for i, item in enumerate(items):
        cmd = item.get("cmd")
        args = shlex.split(cmd, posix=True) if isinstance(cmd, str) else list(cmd or [])
        if not args:
            continue
        cwd = (worktree / str(item.get("cwd") or ".")).resolve()
        if worktree.resolve() not in (cwd, *cwd.parents):
            continue  # a cwd outside the worktree is ignored
        if args[0] == "python":
            args[0] = PYTHON
        else:
            args[0] = shutil.which(args[0]) or args[0]
        probes = [str(p) for p in item["probes"]] if isinstance(item.get("probes"), list) else None
        apps.append(
            App(
                name=str(item.get("name") or f"app {i + 1}"),
                kind=FRONTEND if item.get("kind") == FRONTEND else BACKEND,
                cwd=cwd,
                args=args,
                env={str(k): str(v) for k, v in (item.get("env") or {}).items()},
                probes=probes,
                ready_path=str(item.get("ready_path") or "/"),
            )
        )
    return apps


def enabled(project_config: dict[str, Any], global_cfg: dict[str, Any]) -> bool:
    proj = project_config.get("smoke")
    if isinstance(proj, dict) and "enabled" in proj:
        return bool(proj["enabled"])
    return bool(global_cfg.get("enabled", True))


def detect(
    worktree: Path, project_config: dict[str, Any], max_probes: int = 25
) -> tuple[list[App], set[str]]:
    """Apps to start in this worktree and the Python tools they need installed."""
    cfg = project_config.get("smoke")
    if isinstance(cfg, dict) and isinstance(cfg.get("apps"), list):
        return from_config(worktree, cfg["apps"]), set()
    apps: list[App] = []
    tools: set[str] = set()
    for d in envs.python_dirs(worktree):
        found = _fastapi_app(d)
        if found is None:
            continue
        module, var = found
        pypath = os.pathsep.join([str(d), *([str(d / "src")] if (d / "src").is_dir() else [])])
        rel = d.relative_to(worktree).as_posix()
        apps.append(
            App(
                name=BACKEND if rel == "." else f"{BACKEND} ({rel})",
                kind=BACKEND,
                cwd=d,
                args=[
                    PYTHON,
                    "-m",
                    "uvicorn",
                    f"{module}:{var}",
                    "--host",
                    HOST,
                    "--port",
                    "{port}",
                ],
                env={"PYTHONPATH": pypath},
                ready_path="/openapi.json",
            )
        )
        if "uvicorn" not in envs.requirement_names(d):
            tools.add("uvicorn")
    for d in envs.package_dirs(worktree, "package.json"):
        node = _node_app(worktree, d, max_probes)
        if node is not None:
            apps.append(node)
    return apps, tools


# --- Running --------------------------------------------------------------------------------


def free_port() -> int:
    with socket.socket() as s:
        s.bind((HOST, 0))
        return int(s.getsockname()[1])


async def _discover(client: httpx.AsyncClient, limit: int) -> list[str]:
    """GET routes without path parameters from the app's OpenAPI document."""
    try:
        paths = (await client.get("/openapi.json")).json().get("paths") or {}
    except (httpx.HTTPError, ValueError, AttributeError):
        return ["/"]
    found = sorted(p for p, ops in paths.items() if "get" in ops and "{" not in p)
    return found[:limit] or ["/"]


async def _probe(client: httpx.AsyncClient, path: str, kind: str) -> ProbeResult:
    try:
        r = await client.get(path)
    except httpx.HTTPError as e:
        return ProbeResult(path, None, False, f"{type(e).__name__} {e}"[:120])
    if kind == FRONTEND:
        if r.status_code >= 400:
            return ProbeResult(path, r.status_code, False)
        if any(m in r.text[:300_000] for m in ERROR_MARKERS):
            return ProbeResult(path, r.status_code, False, "error page")
        return ProbeResult(path, r.status_code, True)
    return ProbeResult(path, r.status_code, r.status_code < 500)


async def run_app(
    app: App,
    base_env: dict[str, str],
    *,
    python: str,
    startup_timeout_s: float = 90,
    probe_timeout_s: float = 20,
    max_probes: int = 25,
) -> AppResult:
    port = free_port()
    args = [python if a == PYTHON else a.replace("{port}", str(port)) for a in app.args]
    env = {**base_env, **app.env, "PORT": str(port)}
    proc = StreamProc(args, cwd=app.cwd, env=env)
    log: deque[str] = deque(maxlen=LOG_LINES)

    async def drain() -> None:
        while (line := await proc.next_line(1.0)) is not EOF:
            if isinstance(line, str) and line:
                log.append(line)

    def tail() -> str:
        return "\n".join([*log, *proc.stderr_tail.splitlines()[-LOG_LINES:]])[-2500:]

    try:
        await proc.start()
    except OSError as e:
        return AppResult(app, False, error=f"cannot start: {e}")
    drain_task = asyncio.create_task(drain())
    try:
        async with httpx.AsyncClient(
            base_url=f"http://{HOST}:{port}", timeout=probe_timeout_s
        ) as client:
            deadline = time.monotonic() + startup_timeout_s
            while True:
                if proc.proc is not None and proc.proc.poll() is not None:
                    await asyncio.wait({drain_task}, timeout=2)  # let the log readers finish
                    await asyncio.sleep(0.2)
                    return AppResult(
                        app,
                        False,
                        error=f"exited with code {proc.proc.returncode}",
                        log_tail=tail(),
                    )
                try:
                    await client.get(app.ready_path)
                    break  # any HTTP answer: the server is up
                except httpx.HTTPError:
                    if time.monotonic() > deadline:
                        return AppResult(
                            app,
                            False,
                            error=f"no answer after {startup_timeout_s:g}s",
                            log_tail=tail(),
                        )
                    await asyncio.sleep(0.5)
            paths = app.probes if app.probes is not None else await _discover(client, max_probes)
            probes = [await _probe(client, p, app.kind) for p in paths[:max_probes]]
            return AppResult(
                app, True, probes, log_tail="" if all(p.ok for p in probes) else tail()
            )
    finally:
        await asyncio.to_thread(proc.kill_tree)
        drain_task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await drain_task
        with contextlib.suppress(Exception):
            await proc.wait(5)


async def run(apps: list[App], env: envs.Env, cfg: dict[str, Any]) -> SmokeReport:
    base = {**os.environ, **env.vars}
    report = SmokeReport()
    for app in apps:
        report.apps.append(
            await run_app(
                app,
                base,
                python=str(env.python or sys.executable),
                startup_timeout_s=float(cfg.get("startup_timeout_s") or 90),
                probe_timeout_s=float(cfg.get("probe_timeout_s") or 20),
                max_probes=int(cfg.get("max_probes") or 25),
            )
        )
    return report


# --- Fix tasks ------------------------------------------------------------------------------


def fix_tasks(report: SmokeReport, round_no: int, agent_keys: set[str]) -> list[dict[str, Any]]:
    """One fix task per failing app, in the plan task format."""
    out = []
    for n, res in enumerate(a for a in report.apps if not a.ok):
        agent = "frontend_dev" if res.app.kind == FRONTEND else "backend_dev"
        if agent not in agent_keys:
            agent = "backend_dev" if "backend_dev" in agent_keys else sorted(agent_keys)[0]
        failing = "\n".join(
            f"- GET {p.path} → {p.status or 'no response'} {p.note}".rstrip()
            for p in res.failures()[:10]
        )
        what = (
            f"The {res.app.name} app did not start: {res.error}."
            if not res.started
            else f"These routes of the {res.app.name} app failed the smoke check:\n{failing}"
        )
        out.append(
            {
                "key": f"x{n + 1}",
                "title": f"Fix smoke check failures in {res.app.name} (round {round_no})",
                "description": (
                    f"{what}\n\nStart command: {' '.join(res.app.args)} (cwd {res.app.cwd.name}).\n"
                    f"Server log tail:\n{res.log_tail[-1500:] or '(empty)'}\n\n"
                    "Reproduce locally, fix the cause in the code. If the app needs external "
                    "services or secrets to start, make it start without them for a smoke run."
                ),
                "acceptance_criteria": [
                    f"The {res.app.name} app starts and answers on its ready path",
                    "No probed route returns an error",
                ],
                "agent": agent,
                "depends_on": [],
                "complexity": 3,
                "risk": "medium",
                "reason": "smoke check failure",
                "labels": ["smoke-fix"],
            }
        )
    return out
