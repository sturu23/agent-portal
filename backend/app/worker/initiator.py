"""CTO run for own initiative (core/initiative.py): idle project -> maybe a new goal.

When there is a new picture of the app, the run gets the Read tool and a folder that holds
only copies of those pictures. Nothing is allow-listed, so by the CLI's permission rules a
read outside that folder is refused (not checked live).
"""

import shutil
from dataclasses import replace

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.core import control, initiative
from app.core.events import commit
from app.core.providers.base import Outcome, Provider
from app.core.settings_store import get_setting
from app.db.enums import RunKind
from app.db.models import Project
from app.worker import cto_job


async def execute(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    project_id: int,
    sha: str,
    active_run_ids: set[int] | None = None,
) -> None:
    folder = get_settings().worktree_root_path() / "_cto" / f"project-{project_id}"
    shutil.rmtree(folder, ignore_errors=True)
    async with sm() as session:
        project = await session.get(Project, project_id)
        cto = await cto_job.cto_agent(session)
        if project is None or cto is None:
            return
        files, mark = await initiative.new_screens(session, project.id)
        names = [f"ui-{n}.png" for n in range(1, len(files) + 1)]
        if files:
            folder.mkdir(parents=True)
            for source, name in zip(files, names, strict=True):
                shutil.copyfile(source, folder / name)
        cfg = await get_setting(session, "initiative")
        job = await cto_job.start(
            session,
            cto=cto,
            kind=RunKind.PLAN,
            project_id=project.id,
            task_id=None,
            system_prompt=(
                initiative.KEEP_GOING_SYSTEM if cfg.get("always") else initiative.SYSTEM
            ),
            prompt=await initiative.build_prompt(session, project, names),
            schema=initiative.KEEP_GOING_SCHEMA if cfg.get("always") else initiative.SCHEMA,
            reason="CTO own initiative",
            message=f"The team is idle: the CTO looks for useful work in {project.name}",
            event=initiative.ASKED,
            data={"sha": sha, "ui": mark, "always": bool(cfg.get("always"))},
        )
        await commit(session)

    if files:
        job.request = replace(
            job.request,
            cwd=folder,
            tools=["Read"],
            allowed_tools=[],
            max_turns=len(files) + 3,
            max_tool_calls=len(files) + 1,
        )
    result = await cto_job.call(sm, provider, job, active_run_ids)
    shutil.rmtree(folder, ignore_errors=True)

    async with sm() as session:
        project = await session.get(Project, project_id)
        run, pause = await cto_job.settle(session, job.run_id, result)
        if project is not None and result.outcome == Outcome.SUCCEEDED and result.result:
            await initiative.apply_answer(
                session, project, result.result, run_id=run.id, saw_app=bool(files)
            )
        if pause is not None:
            await control.auto_pause(session, pause[0], until=pause[1])
        await commit(session)
