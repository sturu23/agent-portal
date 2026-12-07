"""Knowledge wiki (spec 6.1), cheap by design.

- Stored, versioned pages; I can edit any of them.
- The Librarian (one Haiku run, only while idle, at most once a day per project) rewrites
  "Overview" and "How it works" from the notes of newly merged tasks.
- "Explain this to me" is one Sonnet run, saved as a page and never repeated by itself.
Changelog and lessons are read from the database and cost nothing. Callers commit.
"""

from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import memory, usage
from app.core.errors import Invalid
from app.core.events import emit
from app.core.settings_store import get_setting
from app.db.enums import ProjectStatus, RunKind, RunStatus, TaskStatus
from app.db.models import Decision, Event, Project, Run, Task, WikiPage, WikiRevision

LIBRARIAN_ASKED = "wiki.librarian_started"
PAGES = {"overview": "მიმოხილვა", "how-it-works": "როგორ მუშაობს"}
PAGE_CHARS = 4000
DIFF_CHARS = 12_000
NOTES = 20

LIBRARIAN_SYSTEM = (
    "You keep a project wiki for its owner. Merge the new notes into the pages. Plain "
    "language, only facts from the input. Return JSON only."
)
LIBRARIAN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done"]},
        "overview": {"type": "string"},
        "how_it_works": {"type": "string"},
    },
    "required": ["status", "overview", "how_it_works"],
}
EXPLAIN_SYSTEM = (
    "You explain software work to its owner in simple words. Only facts from the input. "
    "Return JSON only."
)
EXPLAIN_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "status": {"type": "string", "enum": ["done"]},
        "explanation": {"type": "string"},
    },
    "required": ["status", "explanation"],
}


async def page(session: AsyncSession, project_id: int | None, slug: str) -> WikiPage | None:
    same = (
        WikiPage.project_id.is_(None) if project_id is None else WikiPage.project_id == project_id
    )
    return await session.scalar(select(WikiPage).where(same, WikiPage.slug == slug).limit(1))


async def write(session: AsyncSession, target: WikiPage, body: str, *, by: str) -> None:
    """Save a new version of a page."""
    target.body, target.updated_by = body.strip(), by
    target.version = (target.version or 0) + 1
    target.updated_at = datetime.now(UTC)
    session.add(target)
    await session.flush()
    session.add(
        WikiRevision(page_id=target.id, version=target.version, body=target.body, updated_by=by)
    )
    emit(
        session,
        "wiki.updated",
        actor=by,
        project_id=target.project_id,
        message=f"Wiki page '{target.title}' updated (version {target.version})",
        data={"page_id": target.id},
    )


async def search(session: AsyncSession, text: str, project_id: int | None) -> list[WikiPage]:
    q = select(WikiPage).order_by(WikiPage.updated_at.desc()).limit(50)
    if project_id is not None:
        q = q.where(or_(WikiPage.project_id == project_id, WikiPage.project_id.is_(None)))
    if text.strip():
        like = f"%{text.strip()}%"
        q = q.where(or_(WikiPage.title.ilike(like), WikiPage.body.ilike(like)))
    return list((await session.scalars(q)).all())


async def changelog(session: AsyncSession, project_id: int, limit: int = 50) -> list[Task]:
    q = (
        select(Task)
        .where(Task.project_id == project_id, Task.status == TaskStatus.DONE)
        .order_by(Task.completed_at.desc().nulls_last(), Task.id.desc())
        .limit(limit)
    )
    return list((await session.scalars(q)).all())


async def add_decision(
    session: AsyncSession,
    project_id: int,
    decision: str,
    reason: str,
    *,
    by: str = "user",
    task_id: int | None = None,
) -> Decision:
    if not decision.strip():
        raise Invalid("the decision is empty")
    row = Decision(
        project_id=project_id,
        decision=decision.strip()[:2000],
        reason=reason.strip()[:2000],
        decided_by=by,
        task_id=task_id,
    )
    session.add(row)
    await session.flush()
    emit(
        session,
        "decision.recorded",
        actor=by,
        project_id=project_id,
        task_id=task_id,
        message=f"Decision: {memory.clip(row.decision, 200)}",
    )
    return row


# --- The Librarian ---------------------------------------------------------------------------


async def next_for_librarian(session: AsyncSession) -> int | None:
    """A project with merged work its wiki does not know about yet (no tokens to find out)."""
    cfg = await get_setting(session, "wiki")
    if not cfg.get("enabled"):
        return None
    projects = await session.scalars(
        select(Project.id)
        .where(Project.deleted_at.is_(None), Project.status == ProjectStatus.ACTIVE)
        .order_by(Project.id)
    )
    for project_id in projects.all():
        asked = await session.scalar(
            select(func.count(Event.id)).where(
                Event.project_id == project_id,
                Event.type == LIBRARIAN_ASKED,
                Event.ts >= usage.local_day_start(),
            )
        )
        if not asked and await new_notes(session, project_id):
            return project_id
    return None


async def new_notes(session: AsyncSession, project_id: int) -> list[str]:
    """Notes of tasks merged since the overview was last written."""
    overview = await page(session, project_id, "overview")
    q = (
        select(Task.title, Run.result)
        .join(Run, Run.task_id == Task.id)
        .where(
            Task.project_id == project_id,
            Task.status == TaskStatus.DONE,
            Run.kind == RunKind.DEV,
            Run.status == RunStatus.SUCCEEDED,
        )
        .order_by(Run.id.desc())
        .limit(NOTES)
    )
    if overview is not None:
        q = q.where(Task.completed_at > overview.updated_at)
    found = []
    for title, result in (await session.execute(q)).all():
        note = str((result or {}).get("knowledge_notes") or "").strip()
        if note:
            found.append(f"{memory.clip(title, 80)}: {memory.clip(note, 400)}")
    return list(reversed(found))


async def librarian_prompt(session: AsyncSession, project: Project) -> str:
    cfg = await get_setting(session, "wiki")
    parts = [f"Project: {project.name}", f"Goals:\n{memory.clip(project.goals, 1000)}"]
    for slug in PAGES:
        old = await page(session, project.id, slug)
        if old is not None and old.body:
            parts.append(f"Current page `{slug}`:\n{old.body[:PAGE_CHARS]}")
    parts.append("New notes:\n" + "\n".join(f"- {n}" for n in await new_notes(session, project.id)))
    parts.append(
        "Return `overview` (what it does, status, main parts) and `how_it_works` (the key "
        f"features explained) as Markdown in {cfg.get('language', 'Georgian')}, each under 300 "
        "words."
    )
    return "\n\n".join(parts)


async def apply_librarian(session: AsyncSession, project_id: int, result: dict[str, Any]) -> None:
    for slug, key in (("overview", "overview"), ("how-it-works", "how_it_works")):
        body = str(result.get(key) or "").strip()
        if not body:
            continue
        target = await page(session, project_id, slug) or WikiPage(
            project_id=project_id, slug=slug, title=PAGES[slug], version=0
        )
        await write(session, target, body, by="librarian")


# --- Explain this to me ----------------------------------------------------------------------


async def _task_source(session: AsyncSession, task: Task) -> str:
    run = await session.scalar(
        select(Run)
        .where(Run.task_id == task.id, Run.kind == RunKind.DEV)
        .order_by(Run.id.desc())
        .limit(1)
    )
    res = (run.result if run else None) or {}
    diff = ((run.diff if run else None) or "")[:DIFF_CHARS]
    return (
        f"Task: {task.title}\n{task.description}\n\nResult: {res.get('summary') or ''}\n"
        f"Notes: {res.get('knowledge_notes') or ''}\n\nDiff:\n{diff}"
    )


async def request_explanation(
    session: AsyncSession, *, task_id: int | None = None, page_id: int | None = None
) -> WikiPage:
    """Queue an explanation of a task or a page. An existing one is returned as it is."""
    if task_id is not None:
        task = await session.get(Task, task_id)
        if task is None:
            raise Invalid("no such task")
        source = await _task_source(session, task)
        project_id, slug, title = task.project_id, f"explain-task-{task.id}", task.title
    elif page_id is not None:
        old = await session.get(WikiPage, page_id)
        if old is None or old.project_id is None:
            raise Invalid("only a project page can be explained")
        source = f"{old.title}\n\n{old.body[: PAGE_CHARS * 2]}"
        project_id, slug, title = old.project_id, f"explain-page-{old.id}", old.title
    else:
        raise Invalid("give a task or a page to explain")
    existing = await page(session, project_id, slug)
    if existing is not None and (existing.body or existing.request):
        return existing
    new = existing or WikiPage(
        project_id=project_id, slug=slug, title=f"ახსნა: {title}"[:200], version=0
    )
    new.request = source
    session.add(new)
    await session.flush()
    emit(
        session,
        "wiki.explain_requested",
        actor="user",
        project_id=project_id,
        task_id=task_id,
        message=f"Explanation requested: {memory.clip(title, 120)}",
        data={"page_id": new.id},
    )
    return new


async def pending_explanations(session: AsyncSession) -> list[int]:
    q = select(WikiPage.id).where(WikiPage.request.is_not(None)).order_by(WikiPage.id)
    return list((await session.scalars(q)).all())
