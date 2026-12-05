"""Ready queue: a Redis sorted set ordered by priority (spec 5).

Postgres is the source of truth. The worker rebuilds the set from the DB on every tick,
so Redis can be flushed or restarted at any time without losing work.
"""

from datetime import UTC, datetime

from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.db.enums import ProjectStatus, TaskStatus
from app.db.models import Agent, Project, Task

QUEUE_KEY = "portal:queue:ready"  # name kept: holds every stage the worker can start
QUICK_KEY = "portal:queue:quick"  # the quick tasks among them (they have their own slot)


# Finish what is started before starting new work: merge, review, checks, then new runs.
STAGE_RANK = {
    TaskStatus.AWAITING_APPROVAL: 0,
    TaskStatus.REVIEW: 1,
    TaskStatus.CHECKS: 2,
    TaskStatus.READY: 3,
}


def score(
    priority: int, task_id: int, status: TaskStatus = TaskStatus.READY, quick: bool = False
) -> float:
    """Lower runs first: quick tasks, later pipeline stages, priority 1 before 5, older tasks."""
    rank = STAGE_RANK.get(status, 3) * 1e13 + priority * 1_000_000_000 + task_id
    return rank if quick else rank + 1e14


async def eligible_tasks(session: AsyncSession) -> list[tuple[int, int, TaskStatus, bool]]:
    """(task_id, priority, status, quick) of tasks whose next stage the worker may start now.

    ready: developer run (agent enabled) · checks · review · awaiting_approval once I
    approved the merge. Tasks waiting for retry_at are skipped.
    """
    now = datetime.now(UTC)
    q = (
        select(Task.id, Task.priority, Task.status, Task.quick)
        .join(Project, Project.id == Task.project_id)
        .outerjoin(Agent, Agent.id == Task.assigned_agent_id)
        .where(
            Project.deleted_at.is_(None),
            Project.status == ProjectStatus.ACTIVE,  # pause one project = status paused
            or_(Task.retry_at.is_(None), Task.retry_at <= now),
            or_(
                and_(Task.status == TaskStatus.READY, Agent.enabled.is_(True)),
                Task.status.in_([TaskStatus.CHECKS, TaskStatus.REVIEW]),
                and_(
                    Task.status == TaskStatus.AWAITING_APPROVAL,
                    Task.merge_approved_at.is_not(None),
                ),
            ),
        )
    )
    return [(i, p, TaskStatus(st), bool(qk)) for i, p, st, qk in (await session.execute(q)).all()]


async def rebuild(session: AsyncSession) -> int:
    items = await eligible_tasks(session)
    redis = get_redis()
    await redis.delete(QUEUE_KEY, QUICK_KEY)
    if items:
        await redis.zadd(QUEUE_KEY, {str(i): score(p, i, st, qk) for i, p, st, qk in items})
    if quick_ids := [str(i) for i, _, _, qk in items if qk]:
        await redis.sadd(QUICK_KEY, *quick_ids)
    return len(items)


async def is_quick(task_id: int) -> bool:
    return bool(await get_redis().sismember(QUICK_KEY, str(task_id)))


async def pop() -> int | None:
    popped = await get_redis().zpopmin(QUEUE_KEY)
    return int(popped[0][0]) if popped else None
