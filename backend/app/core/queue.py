"""Ready queue: a Redis sorted set ordered by priority (spec 5).

Postgres is the source of truth. The worker rebuilds the set from the DB on every tick,
so Redis can be flushed or restarted at any time without losing work.
"""

from datetime import UTC, datetime

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.redis import get_redis
from app.db.enums import ProjectStatus, TaskStatus
from app.db.models import Agent, Project, Task

QUEUE_KEY = "portal:queue:ready"


def score(priority: int, task_id: int) -> float:
    """Lower runs first: priority 1 before 5, then older tasks first."""
    return priority * 1_000_000_000 + task_id


async def eligible_ready_tasks(session: AsyncSession) -> list[tuple[int, int]]:
    """(task_id, priority) of ready tasks the worker may start now."""
    now = datetime.now(UTC)
    q = (
        select(Task.id, Task.priority)
        .join(Project, Project.id == Task.project_id)
        .join(Agent, Agent.id == Task.assigned_agent_id)
        .where(
            Task.status == TaskStatus.READY,
            Project.deleted_at.is_(None),
            Project.status == ProjectStatus.ACTIVE,  # pause one project = status paused
            Agent.enabled.is_(True),
            or_(Task.retry_at.is_(None), Task.retry_at <= now),
        )
    )
    return [(i, p) for i, p in (await session.execute(q)).all()]


async def rebuild(session: AsyncSession) -> int:
    items = await eligible_ready_tasks(session)
    redis = get_redis()
    await redis.delete(QUEUE_KEY)
    if items:
        await redis.zadd(QUEUE_KEY, {str(i): score(p, i) for i, p in items})
    return len(items)


async def pop() -> int | None:
    popped = await get_redis().zpopmin(QUEUE_KEY)
    return int(popped[0][0]) if popped else None
