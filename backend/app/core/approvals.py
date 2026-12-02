"""Human approval gates (spec 5, 9.7): plan, merge, cost threshold, Opus over budget.

`request` opens a gate (one pending approval per kind and subject); `decide` records my
decision and applies its effect. Callers commit.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import tasks as task_core
from app.core.errors import Invalid, NotFound
from app.core.events import emit
from app.db.enums import ApprovalKind, ApprovalStatus, TaskStatus
from app.db.models import Approval, Project, Task

K, A, S = ApprovalKind, ApprovalStatus, TaskStatus


async def pending(
    session: AsyncSession, kind: ApprovalKind, *, task_id: int | None, plan_id: int | None = None
) -> Approval | None:
    return await session.scalar(
        select(Approval).where(
            Approval.kind == kind,
            Approval.status == A.PENDING,
            Approval.task_id.is_(None) if task_id is None else Approval.task_id == task_id,
            Approval.plan_id.is_(None) if plan_id is None else Approval.plan_id == plan_id,
        )
    )


async def request(
    session: AsyncSession,
    kind: ApprovalKind,
    *,
    project_id: int,
    message: str,
    task_id: int | None = None,
    plan_id: int | None = None,
    run_id: int | None = None,
    payload: dict[str, Any] | None = None,
) -> Approval:
    existing = await pending(session, kind, task_id=task_id, plan_id=plan_id)
    if existing is not None:
        return existing
    ap = Approval(
        kind=kind,
        status=A.PENDING,
        project_id=project_id,
        task_id=task_id,
        plan_id=plan_id,
        run_id=run_id,
        payload={"message": message, **(payload or {})},
    )
    session.add(ap)
    await session.flush()
    emit(
        session,
        "approval.requested",
        actor="system",
        project_id=project_id,
        task_id=task_id,
        run_id=run_id,
        message=f"Approval needed ({kind}): {message}",
        data={"approval_id": ap.id, "kind": kind.value, "plan_id": plan_id},
    )
    return ap


async def has_approved(session: AsyncSession, kind: ApprovalKind, task_id: int) -> bool:
    q = select(Approval.id).where(
        Approval.kind == kind, Approval.task_id == task_id, Approval.status == A.APPROVED
    )
    return (await session.scalar(q.limit(1))) is not None


async def get(session: AsyncSession, approval_id: int, *, lock: bool = False) -> Approval:
    q = select(Approval).where(Approval.id == approval_id)
    ap = await session.scalar(q.with_for_update() if lock else q)
    if ap is None:
        raise NotFound("approval")
    return ap


async def decide(
    session: AsyncSession, ap: Approval, *, approve: bool, note: str | None = None
) -> None:
    if ap.status != A.PENDING:
        raise Invalid(f"approval #{ap.id} is already {ap.status}")
    ap.status = A.APPROVED if approve else A.REJECTED
    ap.note = note or None
    ap.decided_at = datetime.now(UTC)
    verb = "approved" if approve else "rejected"
    emit(
        session,
        "approval.decided",
        actor="user",
        project_id=ap.project_id,
        task_id=ap.task_id,
        message=f"{ap.kind} {verb}" + (f": {note}" if note else ""),
        data={"approval_id": ap.id, "kind": ap.kind, "approved": approve, "plan_id": ap.plan_id},
    )
    if ap.kind == K.PLAN:
        from app.core import planning  # planning imports this module

        await planning.on_decision(session, ap, approve=approve, note=note)
        return
    if ap.kind == K.BLOCKED and ap.plan_id:
        from app.core import goals  # goals imports this module

        await goals.on_decision(session, ap, approve=approve, note=note)
        return
    task = await task_core.get_task(session, ap.task_id, lock=True) if ap.task_id else None
    if task is None:
        return
    if ap.kind == K.MERGE:
        await _merge_decided(session, task, approve=approve, note=note)
    elif ap.kind in (K.COST, K.OPUS) and approve and S(task.status) == S.BLOCKED:
        await task_core.schedule_task(session, task)
    elif ap.kind == K.BLOCKED and approve and S(task.status) == S.BLOCKED:
        if note:  # my answer to the CTO's question goes to the developer
            task.feedback, task.feedback_kind = f"{note.strip()}", "answer"
        await task_core.schedule_task(session, task)


async def _merge_decided(
    session: AsyncSession, task: Task, *, approve: bool, note: str | None
) -> None:
    if S(task.status) != S.AWAITING_APPROVAL:
        return
    if approve:
        task.merge_approved_at = datetime.now(UTC)  # the worker merges on its next tick
        return
    # Changes requested by me: back to the developer with my note.
    task.feedback, task.feedback_kind = (note or "Changes requested at merge review."), "review"
    task_core.change_status(session, task, S.READY, actor="user", reason="merge rejected")


async def gate_enabled(session: AsyncSession, project: Project, gate: str) -> bool:
    """Per-project override (project.config.approvals) over the global `approvals` setting."""
    from app.core.settings_store import get_setting

    glob = await get_setting(session, "approvals")
    proj = (project.config or {}).get("approvals") or {}
    return bool(proj.get(gate, glob.get(gate, True)))


async def cost_threshold(session: AsyncSession, project: Project) -> int | None:
    from app.core.settings_store import get_setting

    glob = await get_setting(session, "approvals")
    proj = (project.config or {}).get("approvals") or {}
    value = proj.get("cost_threshold_tokens", glob.get("cost_threshold_tokens"))
    return int(value) if value else None
