from fastapi import APIRouter, Depends, Query
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.domain_errors import http_error
from app.core import approvals as core
from app.core.errors import DomainError
from app.core.events import commit
from app.core.statuses import InvalidTransition
from app.db.enums import ApprovalKind, ApprovalStatus
from app.db.models import Approval, Task
from app.schemas.approvals import ApprovalDecision, ApprovalOut, ApproveAll, ApproveAllOut

router = APIRouter(prefix="/approvals", tags=["approvals"])


async def _out(session: AsyncSession, aps: list[Approval]) -> list[ApprovalOut]:
    ids = {a.task_id for a in aps if a.task_id}
    titles = (
        dict((await session.execute(select(Task.id, Task.title).where(Task.id.in_(ids)))).all())
        if ids
        else {}
    )
    out = []
    for a in aps:
        o = ApprovalOut.model_validate(a)
        o.task_title = titles.get(a.task_id) if a.task_id else None
        out.append(o)
    return out


@router.get("", response_model=list[ApprovalOut])
async def list_approvals(
    status: ApprovalStatus | None = None,
    kind: ApprovalKind | None = None,
    project_id: int | None = None,
    limit: int = Query(default=100, ge=1, le=500),
    session: AsyncSession = Depends(get_session),
) -> list[ApprovalOut]:
    q = select(Approval)
    if status is not None:
        q = q.where(Approval.status == status)
    if kind is not None:
        q = q.where(Approval.kind == kind)
    if project_id is not None:
        q = q.where(Approval.project_id == project_id)
    rows = (await session.scalars(q.order_by(Approval.id.desc()).limit(limit))).all()
    return await _out(session, list(rows))


@router.post("/approve-all", response_model=ApproveAllOut)
async def approve_all(body: ApproveAll, session: AsyncSession = Depends(get_session)):
    """Approve every pending approval of one kind (default: merges), optionally per project."""
    q = select(Approval).where(
        Approval.status == ApprovalStatus.PENDING, Approval.kind == body.kind
    )
    if body.project_id is not None:
        q = q.where(Approval.project_id == body.project_id)
    done = []
    for ap in (await session.scalars(q.order_by(Approval.id).with_for_update())).all():
        try:
            await core.decide(session, ap, approve=True)
        except (DomainError, InvalidTransition) as e:
            raise http_error(e) from None
        done.append(ap.id)
    await commit(session)
    return ApproveAllOut(approved=done)


@router.post("/{approval_id}/decide", response_model=ApprovalOut)
async def decide(
    approval_id: int, body: ApprovalDecision, session: AsyncSession = Depends(get_session)
) -> ApprovalOut:
    try:
        ap = await core.get(session, approval_id, lock=True)
        await core.decide(session, ap, approve=body.approve, note=body.note)
    except (DomainError, InvalidTransition) as e:
        raise http_error(e) from None
    await commit(session)
    await session.refresh(ap)
    return (await _out(session, [ap]))[0]
