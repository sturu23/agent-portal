"""Wiki runs (core/wiki.py): the Librarian (Haiku) and "Explain this to me" (Sonnet)."""

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import control, wiki
from app.core.events import commit, emit
from app.core.providers.base import Outcome, Provider
from app.core.settings_store import get_setting
from app.db.enums import RunKind
from app.db.models import Project, WikiPage
from app.worker import cto_job

MAX_OUTPUT = 4000


async def notes(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    project_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    async with sm() as session:
        project = await session.get(Project, project_id)
        cto = await cto_job.cto_agent(session)
        if project is None or cto is None:
            return
        helper = (await get_setting(session, "router")).get("helper_model")
        job = await cto_job.start(
            session,
            cto=cto,
            kind=RunKind.HELPER,
            project_id=project.id,
            task_id=None,
            system_prompt=wiki.LIBRARIAN_SYSTEM,
            prompt=await wiki.librarian_prompt(session, project),
            schema=wiki.LIBRARIAN_SCHEMA,
            reason="helper: wiki librarian",
            message=f"The Librarian updates the wiki of {project.name}",
            event=wiki.LIBRARIAN_ASKED,
            model=helper,
            max_output_tokens=MAX_OUTPUT,
        )
        await commit(session)

    result = await cto_job.call(sm, provider, job, active_run_ids)

    async with sm() as session:
        _, pause = await cto_job.settle(session, job.run_id, result)
        if result.outcome == Outcome.SUCCEEDED and result.result:
            await wiki.apply_librarian(session, project_id, result.result)
        if pause is not None:
            await control.auto_pause(session, pause[0], until=pause[1])
        await commit(session)


async def explain(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    page_id: int,
    active_run_ids: set[int] | None = None,
) -> None:
    async with sm() as session:
        page = await session.get(WikiPage, page_id)
        cto = await cto_job.cto_agent(session)
        if page is None or page.request is None or cto is None or page.project_id is None:
            return
        language = (await get_setting(session, "wiki")).get("language", "Georgian")
        job = await cto_job.start(
            session,
            cto=cto,
            kind=RunKind.HELPER,
            project_id=page.project_id,
            task_id=None,
            system_prompt=wiki.EXPLAIN_SYSTEM,
            prompt=f"Explain this in {language}, simply, under 400 words:\n\n{page.request}",
            schema=wiki.EXPLAIN_SCHEMA,
            reason="explain this to me",
            message=f"Writing '{page.title}'",
            event="wiki.explain_started",
            max_output_tokens=MAX_OUTPUT,
        )
        await commit(session)

    result = await cto_job.call(sm, provider, job, active_run_ids)

    async with sm() as session:
        _, pause = await cto_job.settle(session, job.run_id, result)
        page = await session.get(WikiPage, page_id, with_for_update=True)
        text = str((result.result or {}).get("explanation") or "").strip()
        if page is not None and pause is None:
            page.request = None  # one try: asking again is my click
            if result.outcome == Outcome.SUCCEEDED and text:
                await wiki.write(session, page, text, by="cto")
            else:
                emit(
                    session,
                    "wiki.explain_failed",
                    actor="system",
                    project_id=page.project_id,
                    message=f"Explanation failed: {(result.error or 'no answer')[:200]}",
                )
        if pause is not None:
            await control.auto_pause(session, pause[0], until=pause[1])
        await commit(session)
