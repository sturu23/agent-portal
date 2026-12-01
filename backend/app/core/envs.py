"""Per-project dependency environments for the automated checks.

Each project gets one environment folder outside the repo:
`<ENV_ROOT>/<project-slug>/` with
- `venv/`             a Python venv (dependencies from requirements*.txt / pyproject.toml)
- `node/<dir>/`       `npm ci` output per package.json folder; the task worktree gets a
                      `node_modules` junction (Windows) / symlink pointing there
- `state.json`        hash of the manifests each part was installed from

Installs run only when a manifest's content changed. Install failures raise EnvError:
they are environment problems for me, never sent to the developer agent.
"""

import contextlib
import hashlib
import json
import os
import re
import shutil
import sys
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from app.core.proc import run_cmd

PY_MANIFESTS = (
    "pyproject.toml",
    "requirements.txt",
    "requirements-dev.txt",
    "dev-requirements.txt",
)
NODE_LOCKS = ("package-lock.json", "npm-shrinkwrap.json")
SKIP_DIRS = frozenset({".git", "node_modules", ".venv", "venv", "__pycache__", ".next", "dist"})
# Local-path requirement lines (`-e .`, `.`): the worktree is on PYTHONPATH instead
# (an editable install would point into a worktree that is deleted after merge).
LOCAL_REQ = re.compile(r"^\s*(-e\s+)?(\.|file:|\.\.?[/\\])")
INSTALL_TIMEOUT_S = 1800
OUTPUT_TAIL = 3000


class EnvError(RuntimeError):
    pass


@dataclass
class Env:
    root: Path
    vars: dict[str, str] = field(default_factory=dict)
    installed: list[str] = field(default_factory=list)  # what was (re)installed this time
    python: Path | None = None


def package_dirs(worktree: Path, marker: str) -> list[Path]:
    """The worktree root and first-level folders that contain `marker`."""
    found = [worktree] if (worktree / marker).is_file() else []
    with contextlib.suppress(OSError):
        for e in sorted(os.scandir(worktree), key=lambda e: e.name):
            usable = e.is_dir() and e.name not in SKIP_DIRS and not e.name.startswith(".")
            if usable and (Path(e.path) / marker).is_file():
                found.append(Path(e.path))
    return found


def python_dirs(worktree: Path) -> list[Path]:
    dirs: list[Path] = []
    for m in PY_MANIFESTS:
        for d in package_dirs(worktree, m):
            if d not in dirs:
                dirs.append(d)
    return dirs


def _norm(name: str) -> str:
    return re.split(r"[\s\[<>=!~;@]", name.strip(), maxsplit=1)[0].lower().replace("_", "-")


def pyproject_requirements(path: Path) -> list[str]:
    """Dependencies of a pyproject.toml: project deps, all optional groups, dependency groups."""
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise EnvError(f"cannot read {path.name}: {e}") from None
    project = data.get("project") or {}
    reqs = list(project.get("dependencies") or [])
    for group in (project.get("optional-dependencies") or {}).values():
        reqs += list(group)
    for group in (data.get("dependency-groups") or {}).values():
        reqs += [r for r in group if isinstance(r, str)]  # skip {include-group = ...}
    return [r for r in reqs if not LOCAL_REQ.match(r)]


def requirement_names(d: Path) -> set[str]:
    names: set[str] = set()
    if (d / "pyproject.toml").is_file():
        names |= {_norm(r) for r in pyproject_requirements(d / "pyproject.toml")}
    for f in PY_MANIFESTS[1:]:
        if (d / f).is_file():
            for line in (d / f).read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if line and not line.startswith(("#", "-")):
                    names.add(_norm(line))
    return names


def _hash(files: list[Path], extra: str = "") -> str:
    h = hashlib.sha256(extra.encode())
    for f in sorted(files):
        if f.is_file():
            h.update(f.name.encode() + b"\0" + f.read_bytes())
    return h.hexdigest()


def _tail(text: str) -> str:
    return text[-OUTPUT_TAIL:].strip()


def venv_bin(venv: Path) -> Path:
    return venv / ("Scripts" if sys.platform == "win32" else "bin")


def base_python() -> str:
    return getattr(sys, "_base_executable", None) or sys.executable


async def _ensure_python(env: Env, state: dict[str, str], worktree: Path, tools: set[str]) -> None:
    dirs = python_dirs(worktree)
    if not dirs:
        return
    venv = env.root / "venv"
    python = venv_bin(venv) / ("python.exe" if sys.platform == "win32" else "python")
    manifests = [d / m for d in dirs for m in PY_MANIFESTS]
    digest = _hash(manifests, extra=",".join(sorted(tools)))
    env.python = python
    if state.get("python") == digest and python.is_file():
        return

    if not python.is_file():
        r = await run_cmd([base_python(), "-m", "venv", str(venv)], limit_s=300)
        if r.code != 0:
            raise EnvError(f"creating the venv failed: {_tail(r.err or r.out)}")
    pip = [str(python), "-m", "pip", "install", "--disable-pip-version-check", "-q"]
    for d in dirs:
        reqs: list[str] = []
        if (d / "pyproject.toml").is_file():
            reqs += pyproject_requirements(d / "pyproject.toml")
        for f in PY_MANIFESTS[1:]:
            if (d / f).is_file():
                lines = (d / f).read_text(encoding="utf-8", errors="replace").splitlines()
                reqs += [ln for ln in lines if ln.strip() and not LOCAL_REQ.match(ln)]
        if not reqs:
            continue
        req_file = env.root / f"requirements-{d.name or 'root'}.txt"
        req_file.write_text("\n".join(reqs) + "\n", encoding="utf-8")
        r = await run_cmd([*pip, "-r", str(req_file)], cwd=d, limit_s=INSTALL_TIMEOUT_S)
        if r.code != 0:
            raise EnvError(
                f"pip install for {d.name or 'repo root'} failed: {_tail(r.err or r.out)}"
            )
    if tools:
        r = await run_cmd([*pip, *sorted(tools)], limit_s=INSTALL_TIMEOUT_S)
        if r.code != 0:
            raise EnvError(f"installing {', '.join(sorted(tools))} failed: {_tail(r.err or r.out)}")
    state["python"] = digest
    env.installed.append("python")


def _link(link: Path, target: Path) -> None:
    """node_modules in the worktree -> the shared install (junction needs no admin rights)."""
    if link.is_symlink() or _is_junction(link):
        if Path(os.path.realpath(link)) == Path(os.path.realpath(target)):
            return
        unlink_dir_link(link)
    elif link.exists():
        return  # a real node_modules folder: leave it alone
    if sys.platform == "win32":
        import _winapi

        _winapi.CreateJunction(str(target), str(link))
    else:
        link.symlink_to(target, target_is_directory=True)


def _is_junction(p: Path) -> bool:
    return hasattr(p, "is_junction") and p.is_junction()


def unlink_dir_link(p: Path) -> None:
    """Remove a junction/symlink without touching what it points to."""
    if _is_junction(p):
        os.rmdir(p)
    elif p.is_symlink():
        p.unlink()


def remove_links(worktree: Path) -> None:
    """Unlink node_modules links before a worktree is deleted (never delete the target)."""
    for d in (
        [worktree, *(p for p in worktree.iterdir() if p.is_dir())] if worktree.is_dir() else []
    ):
        nm = d / "node_modules"
        with contextlib.suppress(OSError):
            unlink_dir_link(nm)


async def _ensure_node(env: Env, state: dict[str, str], worktree: Path) -> None:
    npm = shutil.which("npm")
    for d in package_dirs(worktree, "package.json"):
        rel = d.relative_to(worktree).as_posix() or "root"
        target_dir = env.root / "node" / rel.replace("/", "_")
        lock = next((d / n for n in NODE_LOCKS if (d / n).is_file()), None)
        digest = _hash([d / "package.json", *([lock] if lock else [])])
        key = f"node:{rel}"
        if state.get(key) != digest or not (target_dir / "node_modules").is_dir():
            if npm is None:
                raise EnvError("npm is not installed or not on PATH")
            target_dir.mkdir(parents=True, exist_ok=True)
            shutil.copy2(d / "package.json", target_dir / "package.json")
            if lock:
                shutil.copy2(lock, target_dir / lock.name)
            args = [npm, "ci" if lock else "install", "--no-audit", "--no-fund"]
            r = await run_cmd(args, cwd=target_dir, limit_s=INSTALL_TIMEOUT_S)
            if r.code != 0:
                raise EnvError(f"npm {args[1]} for {rel} failed: {_tail(r.err or r.out)}")
            state[key] = digest
            env.installed.append(key)
        _link(d / "node_modules", target_dir / "node_modules")


async def prepare(env_root: Path, project_slug: str, worktree: Path, tools: set[str]) -> Env:
    """Make the project's environment match the worktree's manifests. Raises EnvError.

    `tools`: extra Python packages the detected checks need (e.g. ruff, pytest).
    """
    env = Env(root=env_root / project_slug)
    env.root.mkdir(parents=True, exist_ok=True)
    state_file = env.root / "state.json"
    try:
        state = json.loads(state_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        state = {}
    try:
        await _ensure_python(env, state, worktree, tools)
        await _ensure_node(env, state, worktree)
    finally:
        state_file.write_text(json.dumps(state, indent=1), encoding="utf-8")

    path = os.environ.get("PATH", "")
    if env.python is not None:
        path = str(env.python.parent) + os.pathsep + path
        env.vars["VIRTUAL_ENV"] = str(env.python.parent.parent)
    env.vars["PATH"] = path
    # Keep check byproducts out of the worktree (the portal commits everything there).
    env.vars["PYTHONDONTWRITEBYTECODE"] = "1"
    env.vars["RUFF_CACHE_DIR"] = str(env.root / "ruff-cache")
    return env
