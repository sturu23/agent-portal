"""Idempotent seeding. Safe to run on every start; never overwrites user edits."""

from dataclasses import dataclass, field
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.enums import ProviderKind
from app.db.models import Account, Agent, AgentDelegation, Setting
from app.seed.data import AGENTS, DEFAULT_SETTINGS, SEED_PROMPT_VERSION

PROMPTS_DIR = Path(__file__).parent / "prompts"


def load_prompt(key: str) -> str:
    return (PROMPTS_DIR / f"{key}.md").read_text(encoding="utf-8").strip()


@dataclass
class SeedReport:
    agents_created: list[str] = field(default_factory=list)
    prompts_updated: list[str] = field(default_factory=list)
    settings_created: list[str] = field(default_factory=list)
    accounts_created: list[str] = field(default_factory=list)


async def seed(session: AsyncSession) -> SeedReport:
    report = SeedReport()
    existing = {a.key: a for a in (await session.scalars(select(Agent))).all()}

    for s in AGENTS:
        agent = existing.get(s.key)
        if agent is None:
            agent = Agent(
                key=s.key,
                name=s.name,
                role=s.role,
                system_prompt=load_prompt(s.key),
                default_model=s.default_model,
                allowed_models=list(s.allowed_models),
                allowed_tools=list(s.allowed_tools),
                mcp_servers=[],
                max_turns=s.max_turns,
                max_tool_calls=s.max_tool_calls,
                max_output_tokens=s.max_output_tokens,
                timeout_s=s.timeout_s,
                max_cost_per_task_usd=s.max_cost_per_task_usd,
                enabled=s.enabled,
                is_seed=True,
                prompt_version=SEED_PROMPT_VERSION,
                prompt_customized=False,
            )
            session.add(agent)
            existing[s.key] = agent
            report.agents_created.append(s.key)
        elif (
            agent.is_seed
            and not agent.prompt_customized
            and agent.prompt_version < SEED_PROMPT_VERSION
        ):
            agent.system_prompt = load_prompt(s.key)
            agent.prompt_version = SEED_PROMPT_VERSION
            report.prompts_updated.append(s.key)

    await session.flush()

    # Delegation edges only for agents created in this run (don't undo user edits).
    created = set(report.agents_created)
    for s in AGENTS:
        if s.key not in created:
            continue
        for d in s.can_delegate_to:
            if d in existing:
                await session.execute(
                    pg_insert(AgentDelegation)
                    .values(agent_id=existing[s.key].id, delegate_id=existing[d].id)
                    .on_conflict_do_nothing()
                )

    for key, value in DEFAULT_SETTINGS.items():
        res = await session.execute(
            pg_insert(Setting)
            .values(key=key, value=value)
            .on_conflict_do_nothing()
            .returning(Setting.key)
        )
        if res.scalar_one_or_none():
            report.settings_created.append(key)

    providers = set((await session.scalars(select(Account.provider))).all())
    if ProviderKind.CLAUDE_CODE not in providers:
        session.add(
            Account(
                provider=ProviderKind.CLAUDE_CODE,
                label="Claude Code (subscription)",
                is_active=True,
                meta={},
            )
        )
        report.accounts_created.append(ProviderKind.CLAUDE_CODE.value)
    if ProviderKind.API not in providers:
        session.add(
            Account(provider=ProviderKind.API, label="Anthropic API", is_active=False, meta={})
        )
        report.accounts_created.append(ProviderKind.API.value)

    await session.commit()
    return report
