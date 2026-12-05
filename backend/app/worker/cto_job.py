"""Short CTO runs without tools (goal verification, blocked-task triage).

One run = one prompt built by code (summaries only), no files, no tools, one JSON answer.
`start` records the run, `call` executes it, `settle` records tokens/usage and tells the
caller whether the worker must pause (usage limit). Callers commit.
"""

import asyncio
import contextlib
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.config import get_settings
from app.core import usage
from app.core.events import emit
from app.core.providers.base import Outcome, Provider, RunRequest, RunResult
from app.core.settings_store import get_setting
from app.db.enums import RunKind, RunStatus
from app.db.models import Agent, Run
from app.worker.runner import HEARTBEAT_S, LEASE_S, record_usage

log = logging.getLogger("worker.cto")
MAX_TIMEOUT_S = 240
MAX_OUTPUT_TOKENS = 1500


@dataclass
class Job:
    run_id: int
    request: RunRequest


async def cto_agent(session: AsyncSession) -> Agent | None:
    agent = await session.scalar(select(Agent).where(Agent.key == "cto"))
    return agent if agent is not None and agent.enabled else None


async def start(
    session: AsyncSession,
    *,
    cto: Agent,
    kind: RunKind,
    project_id: int,
    task_id: int | None,
    system_prompt: str,
    prompt: str,
    schema: dict[str, Any],
    reason: str,
    message: str,
    event: str,
    data: dict[str, Any] | None = None,
    model: str | None = None,
    max_output_tokens: int | None = None,
) -> Job:
    """Create the run (and its `run.started`-style event). The caller commits.
    `model`: another model than the CTO's (e.g. the helper model for demo summaries).
    `max_output_tokens`: replaces the CTO cap for this run (Georgian text needs more)."""
    model = model or cto.default_model
    now = datetime.now(UTC)
    timeout = min(cto.timeout_s, MAX_TIMEOUT_S)
    account = await usage.claude_account(session)
    mode = (await get_setting(session, "provider")).get("system_prompt_mode", "replace")
    run = Run(
        task_id=task_id,
        project_id=project_id,
        agent_id=cto.id,
        kind=kind,
        provider="claude_code",
        account_id=account.id if account else None,
        model=model,
        model_reason=reason,
        status=RunStatus.RUNNING,
        context_pack_sizes={"prompt": (len(prompt) + 3) // 4},
        started_at=now,
        lease_until=now + timedelta(seconds=LEASE_S + timeout),
    )
    session.add(run)
    await session.flush()
    emit(
        session,
        event,
        actor="cto",
        project_id=project_id,
        task_id=task_id,
        run_id=run.id,
        message=message,
        data={"model": model, **(data or {})},
    )
    cwd = get_settings().worktree_root_path()
    cwd.mkdir(parents=True, exist_ok=True)
    return Job(
        run_id=run.id,
        request=RunRequest(
            model=model,
            system_prompt=system_prompt,
            prompt=prompt,
            cwd=cwd,
            tools=[],
            max_turns=2,
            max_tool_calls=0,
            timeout_s=timeout,
            max_output_tokens=max_output_tokens or min(cto.max_output_tokens, MAX_OUTPUT_TOKENS),
            result_schema=schema,
            system_prompt_mode=mode,
        ),
    )


async def call(
    sm: async_sessionmaker[AsyncSession],
    provider: Provider,
    job: Job,
    active_run_ids: set[int] | None = None,
) -> RunResult:
    """Run the provider with a lease heartbeat. Never raises."""
    active = active_run_ids if active_run_ids is not None else set()
    active.add(job.run_id)

    async def no_steps(step: Any) -> None:
        return None

    async def never() -> bool:
        return False

    async def heartbeat() -> None:
        while True:
            await asyncio.sleep(HEARTBEAT_S)
            async with sm() as s:
                r = await s.get(Run, job.run_id)
                if r is not None:
                    r.lease_until = datetime.now(UTC) + timedelta(seconds=LEASE_S)
                    await s.commit()

    beat = asyncio.create_task(heartbeat())
    try:
        return await provider.run(job.request, no_steps, never)
    except Exception as e:  # noqa: BLE001 — a provider bug must not leave the plan stuck
        log.exception("provider crashed on CTO run %s", job.run_id)
        return RunResult(outcome=Outcome.PROVIDER_ERROR, error=f"provider crashed: {e}")
    finally:
        beat.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await beat
        active.discard(job.run_id)


async def settle(
    session: AsyncSession, run_id: int, result: RunResult
) -> tuple[Run, tuple[str, datetime] | None]:
    """Store the outcome on the run. Returns (run, pause) — pause = (reason, until) if the
    worker must wait for the usage window (caller calls `control.auto_pause`)."""
    run = await session.get(Run, run_id, with_for_update=True)
    assert run is not None
    record_usage(run, result)
    run.result = result.result
    run.status = {
        Outcome.SUCCEEDED: RunStatus.SUCCEEDED,
        Outcome.TIMEOUT: RunStatus.TIMEOUT,
        Outcome.CANCELLED: RunStatus.CANCELLED,
    }.get(result.outcome, RunStatus.FAILED)
    run.error = None if result.outcome == Outcome.SUCCEEDED else result.error
    pause = None
    if result.rate_limit is not None:
        await usage.record_rate_limit(session, result.rate_limit)
        pause = usage.usage_pause(result.rate_limit, await get_setting(session, "usage_limits"))
    if result.outcome == Outcome.USAGE_LIMITED:
        until = (result.rate_limit and result.rate_limit.resets_at) or datetime.now(
            UTC
        ) + timedelta(hours=1)
        pause = ("Claude usage limit reached", until)
    return run, pause
