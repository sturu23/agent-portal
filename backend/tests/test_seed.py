from sqlalchemy import delete, func, select

from app.db.models import Account, Agent, AgentDelegation, Setting
from app.seed import runner
from app.seed.data import AGENTS, DEFAULT_SETTINGS


async def _counts(session) -> tuple[int, int, int, int]:
    return (
        await session.scalar(select(func.count()).select_from(Agent)),
        await session.scalar(select(func.count()).select_from(AgentDelegation)),
        await session.scalar(select(func.count()).select_from(Setting)),
        await session.scalar(select(func.count()).select_from(Account)),
    )


async def test_seed_is_idempotent(session):
    before = await _counts(session)
    assert before[0] == len(AGENTS)
    assert before[2] == len(DEFAULT_SETTINGS)
    assert before[3] == 2
    report = await runner.seed(session)
    assert report.agents_created == [] and report.settings_created == []
    assert await _counts(session) == before


async def test_seed_keeps_user_edits(session):
    dev = await session.scalar(select(Agent).where(Agent.key == "backend_dev"))
    dev.system_prompt = "mine"
    dev.prompt_customized = True
    dev.enabled = False
    await session.execute(delete(AgentDelegation).where(AgentDelegation.agent_id == dev.id))
    row = await session.get(Setting, "pipeline")
    row.value = {**row.value, "max_review_rounds": 5}
    await session.commit()

    await runner.seed(session)
    await session.refresh(dev)
    await session.refresh(row)
    assert dev.system_prompt == "mine"
    assert dev.enabled is False
    assert row.value["max_review_rounds"] == 5
    n = await session.scalar(
        select(func.count()).select_from(AgentDelegation).where(AgentDelegation.agent_id == dev.id)
    )
    assert n == 0  # removed delegations are not re-created


async def test_prompt_version_bump_updates_only_uncustomized(session, monkeypatch):
    dev = await session.scalar(select(Agent).where(Agent.key == "backend_dev"))
    fe = await session.scalar(select(Agent).where(Agent.key == "frontend_dev"))
    dev.system_prompt, dev.prompt_customized = "mine", True
    fe.system_prompt = "old seed text"
    await session.commit()

    monkeypatch.setattr(runner, "SEED_PROMPT_VERSION", runner.SEED_PROMPT_VERSION + 1)
    report = await runner.seed(session)
    await session.refresh(dev)
    await session.refresh(fe)
    assert "frontend_dev" in report.prompts_updated
    assert "backend_dev" not in report.prompts_updated
    assert fe.system_prompt == runner.load_prompt("frontend_dev")
    assert dev.system_prompt == "mine"


async def test_deleted_seed_agent_is_recreated(session):
    await session.execute(delete(Agent).where(Agent.key == "devops"))
    await session.commit()
    report = await runner.seed(session)
    assert report.agents_created == ["devops"]


BUILDERS = {
    "backend_dev",
    "frontend_dev",
    "qa",
    "architect",
    "devops",
    "docs_writer",
    "data_analyst",
    "data_scientist",
}


def test_builder_prompts_ask_for_knowledge_notes():
    for a in AGENTS:
        has_notes = "knowledge_notes" in runner.load_prompt(a.key)
        assert has_notes == (a.key in BUILDERS), a.key


def test_every_seed_agent_has_a_short_prompt():
    for a in AGENTS:
        prompt = runner.load_prompt(a.key)
        assert 50 < len(prompt) < 1200, a.key  # short + stable for caching
        assert "JSON" in prompt, a.key
        assert a.default_model in a.allowed_models
        assert set(a.can_delegate_to) <= {x.key for x in AGENTS} - {a.key}
