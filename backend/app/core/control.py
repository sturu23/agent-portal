"""Kill switch: pause/resume all workers, cancel one run (spec 5).

Pausing one project uses `projects.status = paused` (the worker skips its tasks).
Worker pause state lives in the `workers` setting (Postgres). Run cancellation is a
Redis key the worker's watchdog polls; if the worker is gone, lease recovery cleans up.
"""

from datetime import datetime
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import emit
from app.core.redis import get_redis
from app.core.settings_store import get_setting, set_setting
from app.db.enums import RunStatus
from app.db.models import Run

CANCEL_KEY = "portal:cancel:{run_id}"
CANCEL_TTL_S = 24 * 3600
# What happens to the task after its run is stopped:
#   block_task  -> task becomes `blocked` (needs a decision)
#   cancel_task -> task becomes `cancelled`
#   retry_task  -> work so far is kept, the developer runs again with my note (NOTE_KEY)
CancelThen = Literal["block_task", "cancel_task", "retry_task"]
THEN_VALUES = ("block_task", "cancel_task", "retry_task")
NOTE_KEY = "portal:retry-note:{run_id}"


async def request_cancel(
    session: AsyncSession, run_id: int, *, then: CancelThen = "block_task", actor: str = "user"
) -> bool:
    """Ask the worker to stop a running run. Returns False if the run is not running."""
    run = await session.get(Run, run_id)
    if run is None or RunStatus(run.status) not in (RunStatus.QUEUED, RunStatus.RUNNING):
        return False
    await get_redis().set(CANCEL_KEY.format(run_id=run_id), then, ex=CANCEL_TTL_S)
    emit(
        session,
        "run.cancel_requested",
        actor=actor,
        project_id=run.project_id,
        task_id=run.task_id,
        run_id=run.id,
        message=f"Cancel requested for run #{run.id}",
        data={"then": then},
    )
    return True


async def cancel_requested(run_id: int) -> CancelThen | None:
    value = await get_redis().get(CANCEL_KEY.format(run_id=run_id))
    return value if value in THEN_VALUES else None


async def clear_cancel(run_id: int) -> None:
    await get_redis().delete(CANCEL_KEY.format(run_id=run_id))


async def set_retry_note(run_id: int, note: str) -> None:
    await get_redis().set(NOTE_KEY.format(run_id=run_id), note, ex=CANCEL_TTL_S)


async def pop_retry_note(run_id: int) -> str | None:
    """My note for a `retry_task` stop (read once)."""
    redis = get_redis()
    key = NOTE_KEY.format(run_id=run_id)
    note = await redis.get(key)
    await redis.delete(key)
    return note


async def pause_workers(
    session: AsyncSession, reason: str, *, until: datetime | None = None, actor: str = "user"
) -> None:
    """Stop starting new runs. `until` = automatic resume time (usage limit, budget)."""
    w = await get_setting(session, "workers")
    w.update(paused=True, paused_reason=reason, paused_until=until.isoformat() if until else None)
    await set_setting(session, "workers", w)
    emit(
        session,
        "worker.paused",
        actor=actor,
        message=f"Workers paused: {reason}"
        + (f" (until {until.isoformat(timespec='minutes')})" if until else ""),
        data={"reason": reason, "until": w["paused_until"]},
    )


async def auto_pause(session: AsyncSession, reason: str, *, until: datetime) -> bool:
    """System pause with automatic resume. Never overrides a manual pause (no `until`)."""
    w = await get_setting(session, "workers")
    if w.get("paused") and not w.get("paused_until"):
        return False
    await pause_workers(session, reason, until=until, actor="system")
    return True


async def resume_workers(session: AsyncSession, *, actor: str = "user", note: str = "") -> None:
    w = await get_setting(session, "workers")
    w.update(paused=False, paused_reason=None, paused_until=None)
    await set_setting(session, "workers", w)
    emit(
        session,
        "worker.resumed",
        actor=actor,
        message="Workers resumed" + (f": {note}" if note else ""),
    )
