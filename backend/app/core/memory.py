"""Agent memory (spec 6), built by code: no extra model calls.

- Lessons: after a rejected review, failed checks or a failed run, one short rule is kept
  for that agent in that project (the newest `max_lessons_per_agent_project`).
- Project notes: the `knowledge_notes` of recently merged tasks, so the next developer
  knows what exists and what bit the last one.

Both go into the developer's prompt. Callers commit.
"""

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.events import emit
from app.core.settings_store import get_setting
from app.db.enums import RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Lesson, Run, Task

LESSON_CHARS = 240
NOTE_CHARS = 300


def clip(text: str, n: int) -> str:
    text = " ".join((text or "").split())
    return text if len(text) <= n else text[: n - 1] + "…"


async def add_lesson(session: AsyncSession, task: Task, source: str, detail: str) -> None:
    """Remember what went wrong on `task` for its developer. Duplicates are skipped."""
    agent = await session.get(Agent, task.assigned_agent_id) if task.assigned_agent_id else None
    if agent is None or not detail.strip():
        return
    text = clip(f"On '{clip(task.title, 60)}': {detail}", LESSON_CHARS)
    mine = (Lesson.project_id == task.project_id, Lesson.agent_key == agent.key)
    if await session.scalar(select(Lesson.id).where(*mine, Lesson.text == text).limit(1)):
        return
    session.add(
        Lesson(
            project_id=task.project_id,
            agent_key=agent.key,
            source=source,
            text=text,
            task_id=task.id,
        )
    )
    await session.flush()
    keep = int((await get_setting(session, "context")).get("max_lessons_per_agent_project", 10))
    newest = select(Lesson.id).where(*mine).order_by(Lesson.id.desc()).limit(keep)
    await session.execute(delete(Lesson).where(*mine, Lesson.id.not_in(newest)))
    emit(
        session,
        "lesson.added",
        actor="system",
        project_id=task.project_id,
        task_id=task.id,
        message=f"{agent.name} learned: {text}",
    )


async def project_notes(session: AsyncSession, task: Task, limit: int) -> list[str]:
    """Notes of the latest merged tasks of the project (not this one), newest last."""
    runs = await session.scalars(
        select(Run)
        .join(Task, Task.id == Run.task_id)
        .where(
            Run.project_id == task.project_id,
            Run.task_id != task.id,
            Run.kind == RunKind.DEV,
            Run.status == RunStatus.SUCCEEDED,
            Task.status == TaskStatus.DONE,
        )
        .order_by(Run.id.desc())
        .limit(limit * 3)
    )
    notes: dict[int, str] = {}  # one per task: its latest run
    for run in runs.all():
        note = clip(str((run.result or {}).get("knowledge_notes") or ""), NOTE_CHARS)
        if note and run.task_id not in notes and len(notes) < limit:
            notes[run.task_id] = note
    return list(reversed(notes.values()))


async def prompt_block(session: AsyncSession, task: Task, agent_key: str) -> str:
    """The memory part of a developer prompt ("" when there is nothing yet)."""
    cfg = await get_setting(session, "context")
    lessons = (
        await session.scalars(
            select(Lesson.text)
            .where(Lesson.project_id == task.project_id, Lesson.agent_key == agent_key)
            .order_by(Lesson.id)
        )
    ).all()
    notes = await project_notes(session, task, int(cfg.get("memory_notes", 5)))
    parts = []
    if notes:
        parts.append(
            "Notes from earlier tasks in this project:\n" + "\n".join(f"- {n}" for n in notes)
        )
    if lessons:
        parts.append(
            "Lessons from earlier problems (do not repeat them):\n"
            + "\n".join(f"- {t}" for t in lessons)
        )
    return "\n\n".join(parts)
