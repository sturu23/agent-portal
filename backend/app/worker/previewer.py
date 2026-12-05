"""Live previews of demos, run by the worker (status-driven: `demos.preview.state`).

requested -> starting -> running (url, expires_at) -> stopped, on my "Stop preview"
(stop_requested), after `demos.preview_minutes`, or when the worker stops. A preview whose
worker died is marked stopped on the next start. Runs while the worker is paused (no tokens).
"""

import asyncio
import contextlib
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import demos, git_ops, preview
from app.core.events import commit, emit
from app.db.models import Demo, Project

log = logging.getLogger("worker.preview")
ACTIVE = ("requested", "starting", "running", "stop_requested")
StartFn = Callable[..., Awaitable[preview.Preview]]


class Previews:
    def __init__(
        self,
        sm: async_sessionmaker[AsyncSession],
        start: StartFn = preview.start,
        stop: Callable[[preview.Preview], Awaitable[None]] = preview.stop,
    ) -> None:
        self.sm = sm
        self._start, self._stop = start, stop
        self.live: dict[int, preview.Preview] = {}
        self.starting: dict[int, asyncio.Task[None]] = {}

    async def _set(self, s: AsyncSession, demo: Demo, **values: object) -> None:
        demo.preview = {**(demo.preview or {}), **values}

    async def startup(self) -> None:
        """Previews of a previous worker are gone (or orphaned): mark them stopped."""
        async with self.sm() as s:
            rows = (
                await s.scalars(select(Demo).where(Demo.preview["state"].astext.in_(ACTIVE)))
            ).all()
            for d in rows:
                state = demos.preview_state(d)
                if state == "requested":
                    continue  # still wanted: starts on the next tick
                checkout, repo = (d.preview or {}).get("checkout"), (d.preview or {}).get("repo")
                if checkout and repo:
                    with contextlib.suppress(Exception):
                        await git_ops.remove_worktree(repo, Path(checkout))
                await self._set(s, d, state="stopped", stopped_reason="worker restarted")
            await commit(s)

    async def reconcile(self) -> None:
        now = datetime.now(UTC)
        spawn: list[tuple[int, str, str, str, dict, int]] = []
        async with self.sm() as s:
            rows = (
                await s.scalars(select(Demo).where(Demo.preview["state"].astext.in_(ACTIVE)))
            ).all()
            for d in rows:
                state = demos.preview_state(d)
                if state == "requested" and d.id not in self.starting and d.id not in self.live:
                    project = await s.get(Project, d.project_id)
                    if project is None or project.deleted_at is not None:
                        await self._set(s, d, state="failed", error="project not found")
                        continue
                    minutes = int((await demos.settings(s)).get("preview_minutes", 30))
                    await self._set(s, d, state="starting", started_at=now.isoformat())
                    spawn.append(
                        (d.id, project.repo_path, project.slug, project.default_branch,
                         dict(project.config or {}), minutes)
                    )  # fmt: skip
                elif state == "stop_requested":
                    await self._halt(s, d, "stopped by you")
                elif state == "running":
                    expires = (d.preview or {}).get("expires_at")
                    if d.id not in self.live:
                        await self._set(s, d, state="stopped", stopped_reason="worker restarted")
                    elif expires and now >= datetime.fromisoformat(expires):
                        await self._halt(s, d, "stopped automatically after its time limit")
            await commit(s)
        for args in spawn:  # after the commit: the job must see `starting`
            self.starting[args[0]] = asyncio.create_task(self._run(*args))

    async def _halt(self, s: AsyncSession, d: Demo, reason: str) -> None:
        task = self.starting.pop(d.id, None)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        p = self.live.pop(d.id, None)
        if p is not None:
            with contextlib.suppress(Exception):
                await self._stop(p)
        await self._set(s, d, state="stopped", stopped_reason=reason, url=None, docs_url=None)
        emit(
            s,
            "demo.preview_stopped",
            actor="system",
            project_id=d.project_id,
            message=f"Live preview of '{demos.clip(d.title, 80)}' {reason}",
            data={"demo_id": d.id},
        )

    async def _run(
        self, demo_id: int, repo: str, slug: str, branch: str, config: dict, minutes: int
    ) -> None:
        try:
            await self._launch(demo_id, repo, slug, branch, config, minutes)
        finally:  # only now: `starting` covers the whole start, including the state update
            self.starting.pop(demo_id, None)

    async def _launch(
        self, demo_id: int, repo: str, slug: str, branch: str, config: dict, minutes: int
    ) -> None:
        try:
            p = await self._start(repo, slug, branch, f"preview-{demo_id}", config)
        except asyncio.CancelledError:
            raise
        except Exception as e:  # noqa: BLE001 — shown on the demo
            log.warning("preview of demo %s failed: %s", demo_id, e)
            async with self.sm() as s:
                d = await s.get(Demo, demo_id, with_for_update=True)
                if d is not None and demos.preview_state(d) == "starting":
                    await self._set(s, d, state="failed", error=str(e)[:1500])
                    emit(
                        s,
                        "demo.preview_failed",
                        actor="system",
                        project_id=d.project_id,
                        message=f"Live preview of '{demos.clip(d.title, 80)}' did not start",
                        data={"demo_id": demo_id},
                    )
                    await commit(s)
            return
        try:
            async with self.sm() as s:
                d = await s.get(Demo, demo_id, with_for_update=True)
                if d is None or demos.preview_state(d) != "starting":  # stopped meanwhile
                    await self._stop(p)
                    return
                self.live[demo_id] = p
                expires = datetime.now(UTC) + timedelta(minutes=minutes)
                await self._set(
                    s,
                    d,
                    state="running",
                    url=p.url,
                    docs_url=p.docs_url,
                    ports=p.ports(),
                    expires_at=expires.isoformat(),
                    checkout=str(p.checkout),
                    repo=p.repo,
                )
                emit(
                    s,
                    "demo.preview_started",
                    actor="system",
                    project_id=d.project_id,
                    message=f"Live preview of '{demos.clip(d.title, 80)}' is running at {p.url}",
                    data={"demo_id": demo_id, "url": p.url},
                )
                await commit(s)
        except BaseException:  # cancelled or DB error mid-update: never leak the apps
            self.live.pop(demo_id, None)
            with contextlib.suppress(Exception):
                await self._stop(p)
            raise

    async def shutdown(self) -> None:
        for t in list(self.starting.values()):
            t.cancel()
        await asyncio.gather(*self.starting.values(), return_exceptions=True)
        async with self.sm() as s:
            for demo_id, p in list(self.live.items()):
                with contextlib.suppress(Exception):
                    await self._stop(p)
                d = await s.get(Demo, demo_id)
                if d is not None:
                    await self._set(
                        s,
                        d,
                        state="stopped",
                        stopped_reason="worker stopped",
                        url=None,
                        docs_url=None,
                    )
            self.live.clear()
            await commit(s)
