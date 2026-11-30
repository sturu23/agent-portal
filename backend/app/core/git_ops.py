"""Git helpers. Phase 1: repo validation. Worktrees/branches/merges arrive in Phase 3."""

import asyncio
import shutil
from dataclasses import dataclass
from pathlib import Path


class RepoError(ValueError):
    pass


@dataclass(frozen=True)
class RepoInfo:
    path: str  # normalized absolute path (repo top level)
    current_branch: str | None


def git_available() -> bool:
    return shutil.which("git") is not None


async def _git(cwd: Path, *args: str, limit_s: float = 15) -> tuple[int, str, str]:
    proc = await asyncio.create_subprocess_exec(
        "git",
        *args,
        cwd=str(cwd),
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    try:
        async with asyncio.timeout(limit_s):
            out, err = await proc.communicate()
    except TimeoutError:
        proc.kill()
        raise RepoError(f"git {' '.join(args)} timed out") from None
    return (
        proc.returncode or 0,
        out.decode(errors="replace").strip(),
        err.decode(errors="replace").strip(),
    )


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
