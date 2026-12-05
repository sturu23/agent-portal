from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.domain_errors import http_error
from app.api.errors import not_found
from app.core import quick
from app.core import tasks as task_core
from app.core.errors import DomainError
from app.core.events import commit
from app.db.models import Project, Task
from app.schemas.quick import QuickCreate, QuickOut, RetryNote, RetryOut

router = APIRouter(tags=["quick"])


async def _task(session: AsyncSession, task_id: int, lock: bool = False) -> Task:
    try:
        return await task_core.get_task(session, task_id, lock=lock)
    except DomainError as e:
        raise http_error(e) from None


@router.post(
    "/projects/{project_id}/quick", response_model=QuickOut, status_code=status.HTTP_201_CREATED
)
async def create_quick(
    project_id: int, body: QuickCreate, session: AsyncSession = Depends(get_session)
) -> QuickOut:
    """Quick change: one developer run (Sonnet) → checks → Haiku review → auto-merge."""
    project = await session.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise not_found("project")
    try:
        task = await quick.create(session, project, body.instruction)
    except DomainError as e:
        raise http_error(e) from None
    await commit(session)
    await session.refresh(task)
    return QuickOut(**await quick.progress(session, task))


@router.get("/quick", response_model=list[QuickOut])
async def list_quick(
    project_id: int | None = None,
    limit: int = Query(default=20, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
) -> list[QuickOut]:
    tasks = await quick.recent(session, project_id, limit)
    return [QuickOut(**await quick.progress(session, t)) for t in tasks]


@router.get("/quick/{task_id}", response_model=QuickOut)
async def get_quick(task_id: int, session: AsyncSession = Depends(get_session)) -> QuickOut:
    """Progress of any task (quick or not)."""
    return QuickOut(**await quick.progress(session, await _task(session, task_id)))


@router.post("/tasks/{task_id}/retry", response_model=RetryOut)
async def retry_with_note(
    task_id: int, body: RetryNote, session: AsyncSession = Depends(get_session)
) -> RetryOut:
    """Stop and retry with my note: a running run is stopped (its work kept) and the
    developer runs again with the note as feedback."""
    task = await _task(session, task_id, lock=True)
    try:
        result = await task_core.retry_with_note(session, task, body.note)
    except DomainError as e:
        raise http_error(e) from None
    await commit(session)
    return RetryOut(task_id=task.id, result=result)
