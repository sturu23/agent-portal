"""`python -m app.core.env_sync`: bring the task's project env up to date (run by portal-test).

A developer adds a dependency to requirements.txt / package.json; before its tests run,
`portal-test` calls this so the project env installs it (only when a manifest changed).
Developers never run installs themselves. Reads PORTAL_ENV_ROOT, PORTAL_PROJECT and
PORTAL_ENV_TOOLS (set by the runner); the worktree is the current directory.
Exit 0: up to date; 3: the install failed (message on stdout).
"""

import asyncio
import os
import sys
from pathlib import Path

from app.core import envs

FAILED = 3


async def sync(env_root: Path, project: str, worktree: Path, tools: set[str]) -> list[str]:
    """What was (re)installed; raises envs.EnvError."""
    env = await envs.prepare(env_root, project, worktree, tools)
    return env.installed


def main() -> int:
    root, project = os.environ.get("PORTAL_ENV_ROOT"), os.environ.get("PORTAL_PROJECT")
    if not root or not project:
        return 0
    tools = {t for t in os.environ.get("PORTAL_ENV_TOOLS", "").split(",") if t}
    try:
        installed = asyncio.run(sync(Path(root), project, Path.cwd(), tools))
    except (envs.EnvError, OSError) as e:
        print(f"installing dependencies failed: {e}")
        return FAILED
    if installed:
        print(f"installed changed dependencies ({', '.join(installed)})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
