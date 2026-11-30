from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.errors import not_found
from app.core import control
from app.core.events import commit
from app.db.models import Run, RunStep
from app.schemas.tasks import RunDetailOut, RunOut, RunStepOut

router = APIRouter(prefix="/runs", tags=["runs"])


class CancelOut(BaseModel):
    requested: bool


@router.get("", response_model=list[RunOut])
async def list_runs(
    task_id: int | None = None,
    project_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> list[Run]:
    q = select(Run)
    if task_id is not None:
        q = q.where(Run.task_id == task_id)
    if project_id is not None:
        q = q.where(Run.project_id == project_id)
    return list((await session.scalars(q.order_by(Run.id.desc()).limit(limit))).all())


@router.get("/{run_id}", response_model=RunDetailOut)
async def get_run(run_id: int, session: AsyncSession = Depends(get_session)) -> RunDetailOut:
    run = await session.get(Run, run_id)
    if run is None:
        raise not_found("run")
    steps = (
        await session.scalars(select(RunStep).where(RunStep.run_id == run_id).order_by(RunStep.seq))
    ).all()
    out = RunDetailOut.model_validate({**RunOut.model_validate(run).model_dump(), "diff": run.diff,
                                       "steps": [RunStepOut.model_validate(s) for s in steps]})  # fmt: skip
    return out


@router.post("/{run_id}/cancel", response_model=CancelOut)
async def cancel_run(run_id: int, session: AsyncSession = Depends(get_session)) -> CancelOut:
    """Stop a running run; its task becomes `blocked` for you to decide what next."""
    if await session.get(Run, run_id) is None:
        raise not_found("run")
    requested = await control.request_cancel(session, run_id, then="block_task", actor="user")
    await commit(session)
    return CancelOut(requested=requested)
