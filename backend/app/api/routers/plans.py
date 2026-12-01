from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.domain_errors import http_error
from app.api.errors import not_found
from app.core import approvals, planning
from app.core.errors import DomainError, Invalid
from app.core.events import commit, emit
from app.db.enums import ApprovalKind, PlanStatus
from app.db.models import Plan, Project
from app.schemas.plans import PlanCreate, PlanOut

router = APIRouter(tags=["plans"])


async def _out(session: AsyncSession, plan: Plan) -> PlanOut:
    out = PlanOut.model_validate(plan)
    ap = await approvals.pending(session, ApprovalKind.PLAN, task_id=None, plan_id=plan.id)
    out.approval_id = ap.id if ap else None
    return out


async def _plan(session: AsyncSession, plan_id: int, lock: bool = False) -> Plan:
    plan = await session.get(Plan, plan_id, with_for_update=lock)
    if plan is None:
        raise not_found("plan")
    return plan


@router.post(
    "/projects/{project_id}/plans", response_model=PlanOut, status_code=status.HTTP_201_CREATED
)
async def create_plan(
    project_id: int, body: PlanCreate, session: AsyncSession = Depends(get_session)
) -> PlanOut:
    """Give the CTO a goal. The worker plans it; the plan then waits for my approval."""
    project = await session.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise not_found("project")
    try:
        plan = await planning.create_plan(session, project, body.goal)
    except DomainError as e:
        raise http_error(e) from None
    await commit(session)
    await session.refresh(plan)
    return await _out(session, plan)


@router.get("/plans", response_model=list[PlanOut])
async def list_plans(
    project_id: int | None = None,
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
) -> list[PlanOut]:
    q = select(Plan)
    if project_id is not None:
        q = q.where(Plan.project_id == project_id)
    plans = (await session.scalars(q.order_by(Plan.id.desc()).limit(limit))).all()
    return [await _out(session, p) for p in plans]


@router.get("/plans/{plan_id}", response_model=PlanOut)
async def get_plan(plan_id: int, session: AsyncSession = Depends(get_session)) -> PlanOut:
    return await _out(session, await _plan(session, plan_id))


@router.post("/plans/{plan_id}/retry", response_model=PlanOut)
async def retry_plan(plan_id: int, session: AsyncSession = Depends(get_session)) -> PlanOut:
    """Queue a failed plan again (same goal)."""
    plan = await _plan(session, plan_id, lock=True)
    if plan.status != PlanStatus.FAILED:
        raise http_error(Invalid(f"only failed plans can be retried (this one is {plan.status})"))
    plan.status, plan.error = PlanStatus.QUEUED, None
    emit(
        session,
        "plan.queued",
        actor="user",
        project_id=plan.project_id,
        message=f"Plan #{plan.id} queued again",
        data={"plan_id": plan.id},
    )
    await commit(session)
    await session.refresh(plan)
    return await _out(session, plan)
