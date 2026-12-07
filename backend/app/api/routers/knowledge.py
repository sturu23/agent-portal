from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.domain_errors import http_error
from app.api.errors import not_found
from app.core import wiki
from app.core.errors import DomainError
from app.core.events import commit, emit
from app.db.models import Decision, Lesson, Project, WikiPage, WikiRevision
from app.schemas.knowledge import (
    ChangeOut,
    DecisionIn,
    DecisionOut,
    ExplainIn,
    LessonOut,
    PageOut,
    PageWrite,
    ProjectKnowledge,
    RevisionOut,
)
from app.schemas.projects import slugify

router = APIRouter(prefix="/knowledge", tags=["knowledge"])


def _out(page: WikiPage) -> PageOut:
    out = PageOut.model_validate(page)
    out.pending = page.request is not None
    return out


async def _project(session: AsyncSession, project_id: int) -> Project:
    project = await session.get(Project, project_id)
    if project is None or project.deleted_at is not None:
        raise not_found("project")
    return project


@router.get("/pages", response_model=list[PageOut])
async def list_pages(
    q: str = Query(default="", max_length=200),
    project_id: int | None = None,
    session: AsyncSession = Depends(get_session),
) -> list[PageOut]:
    return [_out(p) for p in await wiki.search(session, q, project_id)]


@router.post("/pages", response_model=PageOut, status_code=status.HTTP_201_CREATED)
async def create_page(body: PageWrite, session: AsyncSession = Depends(get_session)) -> PageOut:
    if body.project_id is not None:
        await _project(session, body.project_id)
    page = WikiPage(
        project_id=body.project_id, slug=slugify(body.title)[:80], title=body.title, version=0
    )
    await wiki.write(session, page, body.body, by="user")
    await commit(session)
    await session.refresh(page)
    return _out(page)


@router.put("/pages/{page_id}", response_model=PageOut)
async def edit_page(
    page_id: int, body: PageWrite, session: AsyncSession = Depends(get_session)
) -> PageOut:
    page = await session.get(WikiPage, page_id, with_for_update=True)
    if page is None:
        raise not_found("page")
    page.title = body.title
    await wiki.write(session, page, body.body, by="user")
    await commit(session)
    await session.refresh(page)
    return _out(page)


@router.get("/pages/{page_id}/revisions", response_model=list[RevisionOut])
async def revisions(page_id: int, session: AsyncSession = Depends(get_session)):
    q = (
        select(WikiRevision)
        .where(WikiRevision.page_id == page_id)
        .order_by(WikiRevision.version.desc())
        .limit(30)
    )
    return (await session.scalars(q)).all()


@router.post("/explain", response_model=PageOut)
async def explain(body: ExplainIn, session: AsyncSession = Depends(get_session)) -> PageOut:
    """One Sonnet run, saved as a page; asking again returns the saved one."""
    try:
        page = await wiki.request_explanation(session, task_id=body.task_id, page_id=body.page_id)
    except DomainError as e:
        raise http_error(e) from None
    await commit(session)
    await session.refresh(page)
    return _out(page)


@router.get("/projects/{project_id}", response_model=ProjectKnowledge)
async def project_knowledge(
    project_id: int, session: AsyncSession = Depends(get_session)
) -> ProjectKnowledge:
    await _project(session, project_id)
    lessons = await session.scalars(
        select(Lesson).where(Lesson.project_id == project_id).order_by(Lesson.id.desc())
    )
    decisions = await session.scalars(
        select(Decision).where(Decision.project_id == project_id).order_by(Decision.id.desc())
    )
    done = await wiki.changelog(session, project_id)
    return ProjectKnowledge(
        lessons=[LessonOut.model_validate(x) for x in lessons.all()],
        decisions=[DecisionOut.model_validate(x) for x in decisions.all()],
        changelog=[ChangeOut.model_validate(x) for x in done],
    )


@router.post(
    "/projects/{project_id}/decisions",
    response_model=DecisionOut,
    status_code=status.HTTP_201_CREATED,
)
async def add_decision(
    project_id: int, body: DecisionIn, session: AsyncSession = Depends(get_session)
):
    await _project(session, project_id)
    try:
        row = await wiki.add_decision(session, project_id, body.decision, body.reason)
    except DomainError as e:
        raise http_error(e) from None
    await commit(session)
    await session.refresh(row)
    return row


@router.delete("/lessons/{lesson_id}", status_code=status.HTTP_204_NO_CONTENT)
async def forget_lesson(lesson_id: int, session: AsyncSession = Depends(get_session)) -> None:
    lesson = await session.get(Lesson, lesson_id)
    if lesson is None:
        raise not_found("lesson")
    emit(
        session,
        "lesson.removed",
        actor="user",
        project_id=lesson.project_id,
        message=f"Lesson removed: {lesson.text[:200]}",
    )
    await session.delete(lesson)
    await commit(session)
