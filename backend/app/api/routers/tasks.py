from fastapi import APIRouter, Depends, Query, status
from fastapi.responses import JSONResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.domain_errors import http_error
from app.core import control, dag
from app.core import tasks as core
from app.core.errors import DomainError
from app.core.events import commit
from app.core.statuses import ACTIVE, InvalidTransition
from app.db.enums import RunStatus, TaskStatus
from app.db.models import Project, Run, Task, TaskDependency
from app.schemas.tasks import RunOut, TaskCreate, TaskOut, TaskTransition, TaskUpdate

router = APIRouter(prefix="/tasks", tags=["tasks"])


async def _out(session: AsyncSession, task: Task) -> TaskOut:
    out = TaskOut.model_validate(task)
    out.depends_on = await dag.dependency_ids(session, task.id)
    return out


async def _load(session: AsyncSession, task_id: int, lock: bool = False) -> Task:
    try:
        return await core.get_task(session, task_id, lock=lock)
    except DomainError as e:
        raise http_error(e) from None


@router.get("", response_model=list[TaskOut])
async def list_tasks(
    project_id: int | None = None,
    status_: list[TaskStatus] | None = Query(default=None, alias="status"),
    limit: int = Query(default=200, ge=1, le=1000),
    session: AsyncSession = Depends(get_session),
) -> list[TaskOut]:
    q = (
        select(Task)
        .join(Project, Project.id == Task.project_id)
        .where(Project.deleted_at.is_(None))
    )
    if project_id is not None:
        q = q.where(Task.project_id == project_id)
    if status_:
        q = q.where(Task.status.in_(status_))
    tasks = list((await session.scalars(q.order_by(Task.priority, Task.id).limit(limit))).all())
    deps: dict[int, list[int]] = {}
    if tasks:
        rows = await session.execute(
            select(TaskDependency.task_id, TaskDependency.depends_on_id).where(
                TaskDependency.task_id.in_([t.id for t in tasks])
            )
        )
        for t, d in rows.all():
            deps.setdefault(t, []).append(d)
    out = []
    for t in tasks:
        o = TaskOut.model_validate(t)
        o.depends_on = sorted(deps.get(t.id, []))
        out.append(o)
    return out


@router.post(
    "",
    response_model=TaskOut,
    status_code=status.HTTP_201_CREATED,
    responses={409: {"description": "A similar task exists; body has `existing_id`"}},
)
async def create_task(body: TaskCreate, session: AsyncSession = Depends(get_session)):
    try:
        task = await core.create_task(session, **body.model_dump())
    except DomainError as e:
        err = http_error(e)
        existing = getattr(e, "existing_id", None)
        if existing is not None:
            return JSONResponse(
                status_code=err.status_code, content={"detail": err.detail, "existing_id": existing}
            )
        raise err from None
    await commit(session)
    await session.refresh(task)
    return await _out(session, task)


@router.get("/{task_id}", response_model=TaskOut)
async def get_task(task_id: int, session: AsyncSession = Depends(get_session)) -> TaskOut:
    return await _out(session, await _load(session, task_id))


@router.patch("/{task_id}", response_model=TaskOut)
async def update_task(
    task_id: int, body: TaskUpdate, session: AsyncSession = Depends(get_session)
) -> TaskOut:
    task = await _load(session, task_id, lock=True)
    data = body.model_dump(exclude_unset=True)
    for field in ("title", "acceptance_criteria", "priority", "labels", "depends_on"):
        if field in data and data[field] is None:
            data.pop(field)  # explicit null on a non-nullable field = no change
    try:
        await core.update_task(session, task, data)
    except DomainError as e:
        raise http_error(e) from None
    await commit(session)
    await session.refresh(task)
    return await _out(session, task)


@router.post("/{task_id}/run", response_model=TaskOut)
async def run_task(task_id: int, session: AsyncSession = Depends(get_session)) -> TaskOut:
    """Schedule the task: it becomes ready now, or when its dependencies are done."""
    task = await _load(session, task_id, lock=True)
    try:
        await core.schedule_task(session, task)
    except DomainError as e:
        raise http_error(e) from None
    await commit(session)
    await session.refresh(task)
    return await _out(session, task)


@router.post("/{task_id}/transition", response_model=TaskOut)
async def transition_task(
    task_id: int, body: TaskTransition, session: AsyncSession = Depends(get_session)
) -> TaskOut:
    """Move a task back to backlog or cancel it (not while it is running)."""
    task = await _load(session, task_id, lock=True)
    try:
        await core.user_transition(session, task, body.status)
    except (DomainError, InvalidTransition) as e:
        raise http_error(e) from None
    await commit(session)
    await session.refresh(task)
    return await _out(session, task)


@router.post("/{task_id}/cancel", response_model=TaskOut)
async def cancel_task(task_id: int, session: AsyncSession = Depends(get_session)) -> TaskOut:
    """Cancel the task. If it is running, the worker stops the run first, then cancels it."""
    task = await _load(session, task_id, lock=True)
    if TaskStatus(task.status) in ACTIVE:
        run_id = await session.scalar(
            select(Run.id)
            .where(Run.task_id == task.id, Run.status == RunStatus.RUNNING)
            .order_by(Run.id.desc())
            .limit(1)
        )
        if run_id is not None:
            await control.request_cancel(session, run_id, then="cancel_task", actor="user")
            await commit(session)
            await session.refresh(task)
            return await _out(session, task)
    try:
        # No agent run in progress (e.g. queued for checks/review): cancel right away.
        await core.user_transition(session, task, TaskStatus.CANCELLED, idle=True)
    except (DomainError, InvalidTransition) as e:
        raise http_error(e) from None
    await commit(session)
    await session.refresh(task)
    return await _out(session, task)


@router.get("/{task_id}/runs", response_model=list[RunOut])
async def task_runs(task_id: int, session: AsyncSession = Depends(get_session)) -> list[Run]:
    await _load(session, task_id)
    q = select(Run).where(Run.task_id == task_id).order_by(Run.id.desc())
    return list((await session.scalars(q)).all())
