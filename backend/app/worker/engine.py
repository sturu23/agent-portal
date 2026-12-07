"""Worker scheduler: one tick = recover, check pause/budget, start ready runs.

All state is in Postgres: a hard stop is safe. On start, runs left `running` by a previous
worker are failed and their tasks go back to `ready` (single worker per machine). While
running, runs whose lease expired (worker hung) are recovered the same way.
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.core import control, demos, goals, initiative, pacing, queue, triage, usage, wiki
from app.core import tasks as task_core
from app.core.events import commit, emit
from app.core.providers.base import Provider
from app.core.settings_store import get_setting
from app.db.enums import PlanStatus, ProjectStatus, RunKind, RunStatus, TaskStatus
from app.db.models import Plan, Project, Run, Task
from app.worker import (
    demo_job,
    initiator,
    librarian,
    pipeline,
    planner,
    smoker,
    triager,
    verifier,
)
from app.worker.previewer import Previews

log = logging.getLogger("worker")
PROVIDER_RECHECK = timedelta(minutes=5)
# Keys of `Worker.running`: tasks use their id, CTO jobs a negative offset id.
VERIFY_KEY_BASE = 1_000_000
TRIAGE_KEY_BASE = 2_000_000
SMOKE_KEY_BASE = 3_000_000
DEMO_KEY_BASE = 4_000_000
FEEDBACK_KEY_BASE = 5_000_000
INITIATIVE_KEY_BASE = 6_000_000
LIBRARIAN_KEY_BASE = 7_000_000
EXPLAIN_KEY_BASE = 8_000_000


def plan_key(plan_id: int) -> int:
    return -plan_id


def verify_key(plan_id: int) -> int:
    return -(VERIFY_KEY_BASE + plan_id)


def smoke_key(plan_id: int) -> int:
    return -(SMOKE_KEY_BASE + plan_id)


def triage_key(task_id: int) -> int:
    return -(TRIAGE_KEY_BASE + task_id)


def demo_key(demo_id: int) -> int:
    return -(DEMO_KEY_BASE + demo_id)


def feedback_key(demo_id: int) -> int:
    return -(FEEDBACK_KEY_BASE + demo_id)


def initiative_key(project_id: int) -> int:
    return -(INITIATIVE_KEY_BASE + project_id)


def librarian_key(project_id: int) -> int:
    return -(LIBRARIAN_KEY_BASE + project_id)


def explain_key(page_id: int) -> int:
    return -(EXPLAIN_KEY_BASE + page_id)


class ProviderUnavailable(RuntimeError):
    pass


async def recover_runs(
    session: AsyncSession, *, all_running: bool, skip_run_ids: frozenset[int] = frozenset()
) -> list[int]:
    """Fail orphaned runs and put their tasks back to ready."""
    now = datetime.now(UTC)
    q = select(Run).where(Run.status.in_([RunStatus.RUNNING, RunStatus.QUEUED]))
    if not all_running:
        q = q.where(Run.lease_until < now)
    recovered = []
    for run in (await session.scalars(q.with_for_update(skip_locked=True))).all():
        if run.id in skip_run_ids:
            continue
        run.status, run.error = RunStatus.FAILED, "worker stopped during the run"
        run.finished_at, run.lease_until = now, None
        await control.clear_cancel(run.id)
        if run.kind == RunKind.PLAN:
            plan = await session.scalar(select(Plan).where(Plan.run_id == run.id))
            if plan is not None and plan.status == PlanStatus.PLANNING:
                plan.status = PlanStatus.QUEUED
        task = await session.get(Task, run.task_id) if run.task_id else None
        if task is not None and TaskStatus(task.status) == TaskStatus.IN_PROGRESS:
            task_core.change_status(
                session, task, TaskStatus.READY, actor="system", reason="recovered after restart"
            )
        emit(
            session,
            "run.recovered",
            actor="system",
            project_id=run.project_id,
            task_id=run.task_id,
            run_id=run.id,
            message=f"Run #{run.id} was interrupted (worker stopped); task re-queued",
        )
        recovered.append(run.id)
    if recovered:
        await commit(session)
    return recovered


async def _queued_plans(session: AsyncSession) -> list[int]:
    q = (
        select(Plan.id)
        .join(Project, Project.id == Plan.project_id)
        .where(
            Plan.status == PlanStatus.QUEUED,
            Project.deleted_at.is_(None),
            Project.status == ProjectStatus.ACTIVE,
        )
        .order_by(Plan.id)
    )
    return list((await session.scalars(q)).all())


class Worker:
    def __init__(
        self,
        provider_factory: Callable[[], Provider],
        sm: async_sessionmaker[AsyncSession],
        api_provider_factory: Callable[[], Provider] | None = None,
    ) -> None:
        self.provider_factory = provider_factory
        # API fallback (autonomy 4): used only while Claude Pro usage pauses the worker.
        self.api_provider_factory = api_provider_factory
        self.sm = sm
        self.running: dict[int, asyncio.Task[None]] = {}  # task_id -> asyncio task
        self.active_run_ids: set[int] = set()
        self.quick_ids: set[int] = set()  # running quick tasks (own slots: workers.quick_slots)
        self._pause_logged: str | None = None
        self._api_logged: str | None = None
        self.previews = Previews(sm)

    async def startup(self) -> list[int]:
        await self.previews.startup()
        async with self.sm() as s:
            return await recover_runs(s, all_running=True)

    async def _slots(self, s: AsyncSession) -> tuple[int, int]:
        """(free normal slots, free quick slots). Quick tasks use their own slots first, so a
        quick change never waits behind plan work."""
        w = await get_setting(s, "workers")
        cap = min(int(w.get("max_parallel_runs") or 1), get_settings().claude_max_parallel_runs)
        quick_cap = int(w.get("quick_slots", 1) or 0)
        quick_running = len(self.quick_ids & set(self.running))
        normal = max(cap, 1) - (len(self.running) - quick_running)
        return normal, quick_cap - quick_running

    async def _paused(self, s: AsyncSession) -> bool:
        w = await get_setting(s, "workers")
        paused = bool(w.get("paused"))
        until = w.get("paused_until")
        if paused and until and datetime.now(UTC) >= datetime.fromisoformat(until):
            await control.resume_workers(s, actor="system", note="pause window ended")
            await commit(s)
            paused = False
        # Log pause changes once (a paused worker is otherwise silent in the logs).
        state = (
            f"{w.get('paused_reason') or 'paused'} (until {until or 'you resume'})"
            if paused
            else None
        )
        if state != self._pause_logged:
            if state:
                log.warning("worker paused, no new work starts: %s", state)
            elif self._pause_logged is not None:
                log.info("worker resumed")
            self._pause_logged = state
        return paused

    async def _api_fallback(self, s: AsyncSession) -> bool:
        """True if paused by Claude Pro usage and the API fallback may run (within its cap)."""
        if self.api_provider_factory is None or not get_settings().anthropic_api_key:
            return False
        cfg = await get_setting(s, "api_fallback")
        w = await get_setting(s, "workers")
        # Only automatic usage pauses (they have `paused_until`); never my manual pause.
        auto = bool(w.get("paused_until"))
        if not cfg.get("enabled") or not auto or not usage.is_usage_pause(w.get("paused_reason")):
            state = None
        else:
            spent, cap = await usage.api_cost_today(s), float(cfg.get("daily_usd_cap") or 0)
            state = "on" if float(spent) < cap else f"cap reached (${spent:.2f}/${cap:.2f})"
        if state != self._api_logged:
            if state:
                log.warning("API fallback %s", state)
            self._api_logged = state
        return state == "on"

    async def tick(self) -> list[asyncio.Task[None]]:
        """Start as many ready runs as there are free slots. Returns the started tasks."""
        try:
            await self.previews.reconcile()  # live previews run even while paused (no tokens)
        except Exception:
            log.exception("preview reconcile failed")
        async with self.sm() as s:
            await recover_runs(s, all_running=False, skip_run_ids=frozenset(self.active_run_ids))
            api = False
            if await self._paused(s):
                if not await self._api_fallback(s):
                    return []
                api = True
            slots, quick_free = await self._slots(s)
            if slots <= 0 and quick_free <= 0:
                return []
            slots = max(slots, 0)
            today = await pacing.today(s)
            # API fallback runs are capped in USD; the daily token cap stays a safety limit.
            limit = today.cap if api else today.allowance
            if today.used_today >= limit:
                what = (
                    "today's allowance reached"
                    if today.paced and not api and today.allowance < today.cap
                    else "daily token cap reached"
                )
                await control.auto_pause(
                    s,
                    f"{what} ({today.used_today:,}/{limit:,})",
                    until=(today.until if not api else None) or usage.next_local_midnight(),
                )
                await commit(s)
                return []
            plan_ids = await _queued_plans(s)
            if await goals.mark_ready(s):
                await commit(s)
            if await demos.mark_milestones(s):  # after mark_ready: a finished goal wins
                await commit(s)
            verify_ids = [
                i for i in await goals.verifying_plans(s) if verify_key(i) not in self.running
            ]
            triage_ids = [i for i in await triage.pending(s) if triage_key(i) not in self.running]
            smoke_ids = [i for i in await goals.smoke_plans(s) if smoke_key(i) not in self.running]
            demo_ids = [i for i in await demos.pending(s) if demo_key(i) not in self.running]
            feedback_ids = [
                i for i in await demos.feedback_pending(s) if feedback_key(i) not in self.running
            ]
            explain_ids = [
                i for i in await wiki.pending_explanations(s) if explain_key(i) not in self.running
            ]
            cto_jobs = (
                plan_ids or verify_ids or triage_ids or smoke_ids or demo_ids or feedback_ids
            ) or explain_ids
            idea = tidy = None  # wiki and own initiative: only when nothing is going on
            if not cto_jobs and await queue.rebuild(s) == 0:
                if not api and not self.running and slots > 0:
                    tidy = await wiki.next_for_librarian(s)
                    if tidy is None:
                        idea = await initiative.next_project(s)
                if idea is None and tidy is None:
                    return []
            try:
                factory = self.api_provider_factory if api else None
                provider = (factory or self.provider_factory)()
            except ProviderUnavailable as e:
                await control.auto_pause(s, str(e), until=datetime.now(UTC) + PROVIDER_RECHECK)
                await commit(s)
                return []

        started = []
        if tidy is not None:
            t = asyncio.create_task(self._job(librarian.notes, provider, tidy, librarian_key))
            self.running[librarian_key(tidy)] = t
            return [t]
        if idea is not None:
            t = asyncio.create_task(self._initiate(provider, *idea))
            self.running[initiative_key(idea[0])] = t
            return [t]
        for plan_id in plan_ids[:slots]:  # plans first: I am waiting for them
            key = plan_key(plan_id)  # CTO jobs share the running map with tasks (negative keys)
            if key in self.running:
                continue
            t = asyncio.create_task(self._plan(provider, plan_id))
            self.running[key] = t
            started.append(t)
            slots -= 1
        for plan_id in verify_ids[: max(slots, 0)]:  # quick CTO checks that unblock goals
            t = asyncio.create_task(self._verify(provider, plan_id))
            self.running[verify_key(plan_id)] = t
            started.append(t)
            slots -= 1
        for plan_id in smoke_ids[: max(slots, 0)]:  # no tokens: runs the finished app
            t = asyncio.create_task(self._smoke(plan_id))
            self.running[smoke_key(plan_id)] = t
            started.append(t)
            slots -= 1
        for page_id in explain_ids[: max(slots, 0)]:  # I clicked "Explain this to me"
            t = asyncio.create_task(self._job(librarian.explain, provider, page_id, explain_key))
            self.running[explain_key(page_id)] = t
            started.append(t)
            slots -= 1
        for demo_id in feedback_ids[: max(slots, 0)]:  # I am waiting for these
            t = asyncio.create_task(self._job(demo_job.feedback, provider, demo_id, feedback_key))
            self.running[feedback_key(demo_id)] = t
            started.append(t)
            slots -= 1
        for demo_id in demo_ids[: max(slots, 0)]:
            t = asyncio.create_task(self._job(demo_job.build, provider, demo_id, demo_key))
            self.running[demo_key(demo_id)] = t
            started.append(t)
            slots -= 1
        for task_id in triage_ids[: max(slots, 0)]:  # unblock stuck tasks before new work
            t = asyncio.create_task(self._triage(provider, task_id))
            self.running[triage_key(task_id)] = t
            started.append(t)
            slots -= 1
        if (slots > 0 or quick_free > 0) and cto_jobs:
            await self._rebuild_queue()
        # Quick tasks come first in the queue: they take a quick slot, else a normal one.
        while (slots > 0 or quick_free > 0) and (task_id := await queue.pop()) is not None:
            if task_id in self.running:
                continue
            if quick_free > 0 and await queue.is_quick(task_id):
                quick_free -= 1
                self.quick_ids.add(task_id)
            elif slots > 0:
                slots -= 1
            else:
                break  # only quick slots are free; the rest waits (the queue is rebuilt each tick)
            t = asyncio.create_task(self._execute(provider, task_id))
            self.running[task_id] = t
            started.append(t)
        return started

    async def _rebuild_queue(self) -> None:
        async with self.sm() as s:
            await queue.rebuild(s)

    async def _plan(self, provider: Provider, plan_id: int) -> None:
        try:
            await planner.execute(self.sm, provider, plan_id, self.active_run_ids)
        except Exception:
            log.exception("plan %s crashed", plan_id)
        finally:
            self.running.pop(plan_key(plan_id), None)

    async def _initiate(self, provider: Provider, project_id: int, sha: str) -> None:
        try:
            await initiator.execute(self.sm, provider, project_id, sha, self.active_run_ids)
        except Exception:
            log.exception("own initiative for project %s crashed", project_id)
        finally:
            self.running.pop(initiative_key(project_id), None)

    async def _verify(self, provider: Provider, plan_id: int) -> None:
        try:
            await verifier.execute(self.sm, provider, plan_id, self.active_run_ids)
        except Exception:
            log.exception("verification of plan %s crashed", plan_id)
        finally:
            self.running.pop(verify_key(plan_id), None)

    async def _smoke(self, plan_id: int) -> None:
        try:
            await smoker.execute(self.sm, plan_id)
        except Exception:
            log.exception("smoke check of plan %s crashed", plan_id)
        finally:
            self.running.pop(smoke_key(plan_id), None)

    async def _triage(self, provider: Provider, task_id: int) -> None:
        try:
            await triager.execute(self.sm, provider, task_id, self.active_run_ids)
        except Exception:
            log.exception("triage of task %s crashed", task_id)
        finally:
            self.running.pop(triage_key(task_id), None)

    async def _job(
        self,
        fn: Callable[..., Awaitable[None]],
        provider: Provider,
        demo_id: int,
        key: Callable[[int], int],
    ) -> None:
        try:
            await fn(self.sm, provider, demo_id, self.active_run_ids)
        except Exception:
            log.exception("%s %s crashed", fn.__name__, demo_id)
        finally:
            self.running.pop(key(demo_id), None)

    async def _execute(self, provider: Provider, task_id: int) -> None:
        try:
            await pipeline.execute(self.sm, provider, task_id, self.active_run_ids)
        except Exception:
            log.exception("run of task %s crashed", task_id)
        finally:
            self.running.pop(task_id, None)
            self.quick_ids.discard(task_id)

    async def shutdown(self) -> None:
        """Cancel in-flight runs: providers kill their CLI processes; recovery re-queues."""
        for t in list(self.running.values()):
            t.cancel()
        await asyncio.gather(*self.running.values(), return_exceptions=True)
        await self.previews.shutdown()
