"""Live preview of a demo: the app from a throwaway checkout of the default branch, started on
free 127.0.0.1 ports (same detection and environment as the smoke check). No LLM."""

import os
import sys
from dataclasses import dataclass, field
from pathlib import Path

import httpx

from app.config import get_settings
from app.core import envs, git_ops, smoke


class PreviewError(RuntimeError):
    pass


@dataclass
class Preview:
    repo: str
    checkout: Path
    url: str
    docs_url: str | None = None
    apps: list[smoke.LiveApp] = field(default_factory=list)

    def ports(self) -> dict[str, int]:
        return {a.app.name: a.port for a in self.apps}


MAX_HTML_CHECKS = 25


def docs_url(apps: list[smoke.LiveApp]) -> str | None:
    """FastAPI's interactive API docs, shown as a secondary link."""
    for a in apps:
        if a.app.kind == smoke.BACKEND and a.app.ready_path == "/openapi.json":
            return a.base_url + "/docs"
    return None


async def entry_url(apps: list[smoke.LiveApp]) -> str:
    """The page to open: the first frontend's `/`, else the first backend page that serves
    HTML (`/` first, then the GET routes without parameters), else `/` (never the API docs)."""
    for a in apps:
        if a.app.kind == smoke.FRONTEND:
            return a.base_url + "/"
    for a in apps:
        async with httpx.AsyncClient(base_url=a.base_url, timeout=10) as client:
            routes = await smoke.discover(client, MAX_HTML_CHECKS)
            pages = await smoke.html_pages(client, routes, 1)
        if pages:
            return a.base_url + pages[0]
    return apps[0].base_url + "/"


async def stop(p: Preview) -> None:
    for a in reversed(p.apps):
        await a.stop()
    await git_ops.remove_worktree(p.repo, p.checkout)


async def start(
    repo: str, slug: str, branch: str, name: str, config: dict, startup_timeout_s: float = 120
) -> Preview:
    """Check out `branch`, prepare the environment, start every detected app. Raises
    PreviewError (with the server log) and cleans up when something does not start."""
    settings = get_settings()
    try:
        path = await git_ops.detached_checkout(
            repo, settings.worktree_root_path(), slug, name, branch
        )
    except git_ops.RepoError as e:
        raise PreviewError(f"checkout failed: {e}") from e
    p = Preview(repo=repo, checkout=path, url="")
    try:
        found, tools = smoke.detect(path, config, 1)
        if not found:
            raise PreviewError("no app detected (FastAPI, Next.js or Vite)")
        env = await envs.prepare(settings.env_root_path(), slug, path, tools)
        base = {**os.environ, **env.vars}
        python = str(env.python or sys.executable)
        # backends first, so a frontend that calls them finds them up
        for app in sorted(found, key=lambda a: a.kind != smoke.BACKEND):
            live = smoke.LiveApp(app, base, python)
            p.apps.append(live)
            async with httpx.AsyncClient(base_url=live.base_url, timeout=10) as client:
                error = await live.start(client, startup_timeout_s)
            if error is not None:
                raise PreviewError(f"{app.name}: {error}\n{live.tail()[-800:]}")
        p.url, p.docs_url = await entry_url(p.apps), docs_url(p.apps)
        return p
    except BaseException as e:
        await stop(p)
        if isinstance(e, envs.EnvError):
            raise PreviewError(f"environment error: {str(e)[:300]}") from e
        raise
