"""Agent memory: lessons from problems and notes of merged tasks reach the next developer."""

import pytest
from sqlalchemy import select

from app.core import memory
from app.core.context import build_task_prompt
from app.core.events import commit
from app.core.settings_store import get_setting, set_setting
from app.db.enums import RunKind, RunStatus, TaskStatus
from app.db.models import Agent, Lesson, Project, Run, Task


@pytest.fixture
async def project(session) -> Project:
    p = Project(name="Shop", slug="shop", repo_path="x")
    session.add(p)
    await commit(session)
    return p


async def make_task(session, project, title, status=TaskStatus.READY) -> Task:
    dev = await session.scalar(select(Agent.id).where(Agent.key == "backend_dev"))
    t = Task(project_id=project.id, title=title, assigned_agent_id=dev, status=status)
    session.add(t)
    await session.flush()
    return t


async def test_lessons_are_deduplicated_and_capped(session, project):
    cfg = await get_setting(session, "context")
    await set_setting(session, "context", {**cfg, "max_lessons_per_agent_project": 3})
    task = await make_task(session, project, "Add items")
    for n in (1, 2, 2, 3, 4):
        await memory.add_lesson(session, task, "run", f"problem {n}")
    await commit(session)

    texts = (await session.scalars(select(Lesson.text).order_by(Lesson.id))).all()
    assert [t[-1] for t in texts] == ["2", "3", "4"]


async def test_next_developer_gets_notes_and_lessons(session, project):
    done = await make_task(session, project, "Models", TaskStatus.DONE)
    session.add(
        Run(
            task_id=done.id,
            project_id=project.id,
            kind=RunKind.DEV,
            provider="claude_code",
            model="m",
            status=RunStatus.SUCCEEDED,
            result={"knowledge_notes": "Items live in app/items.py"},
        )
    )
    task = await make_task(session, project, "Add items")
    await memory.add_lesson(session, task, "run", "there is no internet access")

    block = await memory.prompt_block(session, task, "backend_dev")
    prompt, sizes = build_task_prompt(task, project, "task/1", memory=block)

    assert "app/items.py" in prompt and "no internet access" in prompt
    assert sizes["memory"] > 0
    assert await memory.prompt_block(session, task, "frontend_dev") == (
        "Notes from earlier tasks in this project:\n- Items live in app/items.py"
    )
