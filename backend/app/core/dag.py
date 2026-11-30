"""Task dependency graph (DAG): validation and readiness.

A task is ready to run when every task it depends on is `done` (spec 5).
"""

from collections.abc import Iterable, Mapping

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import Invalid
from app.db.enums import TaskStatus
from app.db.models import Task, TaskDependency


def find_cycle(edges: Mapping[int, Iterable[int]]) -> list[int] | None:
    """Return one cycle as a list of task ids (first id repeated at the end), or None.

    `edges[task] = tasks it depends on`. Iterative DFS, so deep graphs can't overflow.
    """
    white, grey, black = 0, 1, 2
    color: dict[int, int] = {}
    for root in edges:
        if color.get(root, white) != white:
            continue
        stack: list[tuple[int, list[int]]] = [(root, list(edges.get(root, ())))]
        path = [root]
        color[root] = grey
        while stack:
            node, children = stack[-1]
            if not children:
                color[node] = black
                stack.pop()
                path.pop()
                continue
            child = children.pop()
            state = color.get(child, white)
            if state == grey:
                return [*path[path.index(child) :], child]
            if state == white:
                color[child] = grey
                path.append(child)
                stack.append((child, list(edges.get(child, ()))))
    return None


def deps_satisfied(dep_statuses: Iterable[TaskStatus]) -> bool:
    return all(s == TaskStatus.DONE for s in dep_statuses)


async def dependency_ids(session: AsyncSession, task_id: int) -> list[int]:
    q = select(TaskDependency.depends_on_id).where(TaskDependency.task_id == task_id)
    return sorted((await session.scalars(q)).all())


async def dependencies_done(session: AsyncSession, task_id: int) -> bool:
    q = (
        select(Task.status)
        .join(TaskDependency, TaskDependency.depends_on_id == Task.id)
        .where(TaskDependency.task_id == task_id)
    )
    return deps_satisfied((await session.scalars(q)).all())


async def set_dependencies(session: AsyncSession, task: Task, dep_ids: Iterable[int]) -> list[int]:
    """Replace `task`'s dependencies. Same project only, no self-edges, no cycles."""
    wanted = sorted(set(dep_ids))
    if task.id in wanted:
        raise Invalid("a task cannot depend on itself")
    if wanted:
        found = dict(
            (
                await session.execute(select(Task.id, Task.project_id).where(Task.id.in_(wanted)))
            ).all()
        )
        missing = [i for i in wanted if i not in found]
        if missing:
            raise Invalid(f"unknown dependency task(s): {missing}")
        other = [i for i, p in found.items() if p != task.project_id]
        if other:
            raise Invalid(f"dependencies must be in the same project: {sorted(other)}")

    rows = await session.execute(
        select(TaskDependency.task_id, TaskDependency.depends_on_id)
        .join(Task, Task.id == TaskDependency.task_id)
        .where(Task.project_id == task.project_id, TaskDependency.task_id != task.id)
    )
    edges: dict[int, set[int]] = {}
    for t, d in rows.all():
        edges.setdefault(t, set()).add(d)
    edges[task.id] = set(wanted)
    cycle = find_cycle(edges)
    if cycle:
        raise Invalid("dependency cycle: " + " -> ".join(f"#{i}" for i in cycle))

    await session.execute(delete(TaskDependency).where(TaskDependency.task_id == task.id))
    for d in wanted:
        session.add(TaskDependency(task_id=task.id, depends_on_id=d))
    await session.flush()
    return wanted


async def dependents(session: AsyncSession, task_id: int) -> list[Task]:
    q = (
        select(Task)
        .join(TaskDependency, TaskDependency.task_id == Task.id)
        .where(TaskDependency.depends_on_id == task_id)
        .order_by(Task.id)
    )
    return list((await session.scalars(q)).all())
