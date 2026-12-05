from datetime import UTC, datetime

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.domain_errors import http_error
from app.api.errors import not_found
from app.core import demos
from app.core.errors import DomainError
from app.core.events import commit
from app.db.enums import DemoStatus
from app.db.models import Demo, Project
from app.schemas.demos import DemoCounts, DemoOut, FeedbackIn, RegenerateIn

router = APIRouter(prefix="/demos", tags=["demos"])


async def _out(session: AsyncSession, demo: Demo) -> DemoOut:
    out = DemoOut.model_validate(demo)
    project = await session.get(Project, demo.project_id)
    out.project_name = project.name if project else ""
    return out


async def _demo(session: AsyncSession, demo_id: int, lock: bool = False) -> Demo:
    demo = await session.get(Demo, demo_id, with_for_update=lock)
    if demo is None:
        raise not_found("demo")
    return demo


@router.get("", response_model=list[DemoOut])
async def list_demos(
    project_id: int | None = Query(default=None),
    plan_id: int | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_session),
) -> list[DemoOut]:
    q = (
        select(Demo)
        .join(Project, Project.id == Demo.project_id)
        .where(Project.deleted_at.is_(None))
        .order_by(Demo.id.desc())
        .limit(limit)
    )
    if project_id is not None:
        q = q.where(Demo.project_id == project_id)
    if plan_id is not None:
        q = q.where(Demo.plan_id == plan_id)
    return [await _out(session, d) for d in (await session.scalars(q)).all()]


@router.get("/counts", response_model=DemoCounts)
async def counts(session: AsyncSession = Depends(get_session)) -> DemoCounts:
    q = (
        select(func.count(Demo.id))
        .join(Project, Project.id == Demo.project_id)
        .where(
            Demo.status == DemoStatus.READY,
            Demo.seen_at.is_(None),
            Project.deleted_at.is_(None),
        )
    )
    return DemoCounts(unseen=int(await session.scalar(q) or 0))


@router.get("/{demo_id}", response_model=DemoOut)
async def get_demo(demo_id: int, session: AsyncSession = Depends(get_session)) -> DemoOut:
    return await _out(session, await _demo(session, demo_id))


@router.post("/{demo_id}/seen", response_model=DemoOut)
async def mark_seen(demo_id: int, session: AsyncSession = Depends(get_session)) -> DemoOut:
    demo = await _demo(session, demo_id, lock=True)
    if demo.status == DemoStatus.READY and demo.seen_at is None:
        demo.seen_at = datetime.now(UTC)  # a view marker, not a state change: no event
        await commit(session)
    return await _out(session, demo)


@router.post("/{demo_id}/feedback", response_model=DemoOut)
async def send_feedback(
    demo_id: int, body: FeedbackIn, session: AsyncSession = Depends(get_session)
) -> DemoOut:
    """My feedback: the CTO turns it into follow-up tasks. Empty = looks good, continue."""
    demo = await _demo(session, demo_id, lock=True)
    try:
        await demos.submit_feedback(session, demo, body.text)
    except DomainError as e:
        raise http_error(e) from None
    await commit(session)
    return await _out(session, demo)


@router.post("/{demo_id}/regenerate", response_model=DemoOut)
async def regenerate(
    demo_id: int, body: RegenerateIn, session: AsyncSession = Depends(get_session)
) -> DemoOut:
    """Write the summary again; `screenshots`: also retake screenshots from main first."""
    demo = await _demo(session, demo_id, lock=True)
    try:
        demos.regenerate(session, demo, screenshots=body.screenshots)
    except DomainError as e:
        raise http_error(e) from None
    await commit(session)
    return await _out(session, demo)


@router.post("/{demo_id}/preview", response_model=DemoOut)
async def start_preview(demo_id: int, session: AsyncSession = Depends(get_session)) -> DemoOut:
    """Ask the worker to start the app from main; poll until `preview.state` is running."""
    demo = await _demo(session, demo_id, lock=True)
    demos.request_preview(session, demo)
    await commit(session)
    return await _out(session, demo)


@router.post("/{demo_id}/preview/stop", response_model=DemoOut)
async def stop_preview(demo_id: int, session: AsyncSession = Depends(get_session)) -> DemoOut:
    demo = await _demo(session, demo_id, lock=True)
    demos.request_stop(session, demo)
    await commit(session)
    return await _out(session, demo)


@router.get("/{demo_id}/screenshots/{name}", response_class=FileResponse)
async def screenshot(
    demo_id: int, name: str, session: AsyncSession = Depends(get_session)
) -> FileResponse:
    path = demos.screenshot_path(await _demo(session, demo_id), name)
    if path is None:
        raise not_found("screenshot")
    return FileResponse(path, media_type="image/png")
