"""Git helpers: repo validation, task worktrees, rebase and fast-forward merge."""

import asyncio
import shutil
from dataclasses import dataclass
from pathlib import Path

from app.core.proc import run_cmd


class RepoError(ValueError):
    pass


@dataclass(frozen=True)
class RepoInfo:
    path: str  # normalized absolute path (repo top level)
    current_branch: str | None


def git_available() -> bool:
    return shutil.which("git") is not None


async def _git(cwd: Path, *args: str, limit_s: float = 15) -> tuple[int, str, str]:
    r = await run_cmd(["git", *args], cwd=cwd, limit_s=limit_s)
    if r.timed_out:
        raise RepoError(f"git {' '.join(args)} timed out")
    return r.code, r.out, r.err


def _check_dir(path: str) -> Path:
    p = Path(path).expanduser()
    if not p.is_absolute():
        raise RepoError("repo_path must be an absolute path")
    if not p.is_dir():
        raise RepoError(f"repo_path does not exist or is not a directory: {p}")
    return p.resolve()


async def validate_repo(path: str) -> RepoInfo:
    """Ensure `path` exists and is the top level of a git work tree."""
    if not git_available():
        raise RepoError("git is not installed or not on PATH")
    p = await asyncio.to_thread(_check_dir, path)

    code, top, _ = await _git(p, "rev-parse", "--show-toplevel")
    if code != 0:
        raise RepoError(f"not a git repository: {p}")
    top_path = await asyncio.to_thread(lambda: Path(top).resolve())
    if top_path != p:
        raise RepoError(f"repo_path must be the repository root ({top_path})")

    code, branch, _ = await _git(p, "symbolic-ref", "--quiet", "--short", "HEAD")
    return RepoInfo(path=str(top_path), current_branch=branch if code == 0 and branch else None)


async def branch_exists(repo: str, branch: str) -> bool:
    code, _, _ = await _git(Path(repo), "rev-parse", "--verify", "--quiet", f"refs/heads/{branch}")
    return code == 0


# --- Task worktrees -------------------------------------------------------------------

AGENT_IDENTITY = ("-c", "user.name=Agent Portal", "-c", "user.email=agent-portal@localhost")
DIFF_MAX_CHARS = 200_000


@dataclass(frozen=True)
class Worktree:
    path: Path
    branch: str
    base_branch: str


INSTRUCTION_FILES = ("CLAUDE.md", "AGENTS.md")
# Check byproducts and dependency links that must never land on a task branch.
NEVER_COMMIT = tuple(
    f":(exclude,glob){p}"
    for p in (
        "**/node_modules",  # the link itself
        "**/node_modules/**",
        "**/__pycache__/**",
        "**/.pytest_cache/**",
        "**/.ruff_cache/**",
    )
)


def foreign_instruction_files(root: Path) -> list[Path]:
    """Agent instruction files in folders ABOVE the worktree root.

    Claude Code loads CLAUDE.md (and AGENTS.md via a built-in plugin) from parent folders,
    so an agent working under such a folder would get rules from another project.
    """
    found = []
    for parent in root.resolve().parents:
        found += [parent / n for n in INSTRUCTION_FILES if (parent / n).is_file()]
    return found


def task_branch(task_id: int, slug: str) -> str:
    return f"task/{task_id}-{slug[:40].strip('-') or 'task'}"


async def _worktree_path(root: Path, project_slug: str, name: str) -> Path:
    root = await asyncio.to_thread(root.resolve)
    path = await asyncio.to_thread((root / project_slug / name).resolve)
    if root not in path.parents:
        raise RepoError(f"worktree path escapes WORKTREE_ROOT: {path}")
    foreign = await asyncio.to_thread(foreign_instruction_files, root)
    if foreign:
        raise RepoError(
            f"WORKTREE_ROOT ({root}) is inside a folder with {foreign[0]}; agents would load it. "
            "Set WORKTREE_ROOT in .env to a folder outside any project (or leave it empty)."
        )
    return path


async def ensure_worktree(
    repo: str,
    root: Path,
    project_slug: str,
    task_id: int,
    slug: str,
    base_branch: str,
    branch: str | None = None,
) -> Worktree:
    """Create (or reuse) the task's worktree on branch task/<id>-<slug>. Never touches main.

    `branch`: the task's existing branch (kept even if the title changed since).
    """
    branch = branch or task_branch(task_id, slug)
    path = await _worktree_path(root, project_slug, f"task-{task_id}")

    if path.exists():
        code, current, _ = await _git(path, "symbolic-ref", "--quiet", "--short", "HEAD")
        if code == 0 and current == branch:
            return Worktree(path, branch, base_branch)
        raise RepoError(f"{path} exists but is not the worktree of {branch}")

    await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
    if await branch_exists(repo, branch):
        args = ("worktree", "add", str(path), branch)
    else:
        args = ("worktree", "add", "-b", branch, str(path), base_branch)
    code, _, err = await _git(Path(repo), *args, limit_s=60)
    if code != 0:
        raise RepoError(f"git worktree add failed: {err[:500]}")
    return Worktree(path, branch, base_branch)


async def commit_all(wt: Worktree, message: str) -> str | None:
    """Commit every change in the worktree to its task branch. Returns the sha, or None."""
    code, current, _ = await _git(wt.path, "symbolic-ref", "--quiet", "--short", "HEAD")
    if code != 0 or current != wt.branch:
        raise RepoError(f"refusing to commit: worktree is on '{current}', not '{wt.branch}'")
    await _git(wt.path, "add", "-A", "--", ".", *NEVER_COMMIT, limit_s=60)
    code, _, _ = await _git(wt.path, "diff", "--cached", "--quiet")
    if code == 0:
        return None  # nothing to commit
    code, _, err = await _git(wt.path, *AGENT_IDENTITY, "commit", "-q", "-m", message, limit_s=60)
    if code != 0:
        raise RepoError(f"git commit failed: {err[:500]}")
    _, sha, _ = await _git(wt.path, "rev-parse", "HEAD")
    return sha


async def branch_diff(wt: Worktree) -> tuple[str, list[str]]:
    """Diff of the task branch against its base (what a merge would bring in)."""
    rng = f"{wt.base_branch}...HEAD"
    _, names, _ = await _git(wt.path, "diff", "--name-only", rng, limit_s=60)
    _, diff, _ = await _git(wt.path, "diff", rng, limit_s=60)
    if len(diff) > DIFF_MAX_CHARS:
        diff = diff[:DIFF_MAX_CHARS] + "\n… (diff truncated)"
    return diff, [n for n in names.splitlines() if n]


async def detached_checkout(repo: str, root: Path, project_slug: str, name: str, ref: str) -> Path:
    """A throwaway read-only checkout of `ref` (CTO planning). Replaces an old one."""
    path = await _worktree_path(root, project_slug, name)
    if path.exists():
        await remove_worktree(repo, path)
    await asyncio.to_thread(path.parent.mkdir, parents=True, exist_ok=True)
    code, _, err = await _git(Path(repo), "worktree", "add", "--detach", str(path), ref, limit_s=60)
    if code != 0:
        raise RepoError(f"git worktree add failed: {err[:500]}")
    return path


async def remove_worktree(repo: str, path: Path, *, delete_branch: str | None = None) -> None:
    """Remove a worktree (and optionally its branch). Missing worktrees are fine."""
    from app.core.envs import remove_links  # dependency links must not be followed

    await asyncio.to_thread(remove_links, path)
    await _git(Path(repo), "worktree", "remove", "--force", str(path), limit_s=60)
    await asyncio.to_thread(shutil.rmtree, path, True)  # leftovers (ignore_errors=True)
    await _git(Path(repo), "worktree", "prune")
    if delete_branch:
        await _git(Path(repo), "branch", "-D", delete_branch)


async def rev_parse(cwd: Path, ref: str) -> str | None:
    code, sha, _ = await _git(cwd, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return sha if code == 0 and sha else None
