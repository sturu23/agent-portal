from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.errors import bad_request, conflict, not_found
from app.db.models import Agent, AgentDelegation
from app.schemas.agents import AgentCreate, AgentOut, AgentUpdate
from app.seed.data import SEED_PROMPT_VERSION
from app.seed.runner import load_prompt

router = APIRouter(prefix="/agents", tags=["agents"])


def to_out(agent: Agent, delegates: list[str]) -> AgentOut:
    data = {c: getattr(agent, c) for c in AgentOut.model_fields if c != "can_delegate_to"}
    return AgentOut(**data, can_delegate_to=sorted(delegates))


async def delegate_keys(session: AsyncSession, agent_ids: list[int]) -> dict[int, list[str]]:
    """agent_id -> keys of agents it may delegate to."""
    rows = await session.execute(
        select(AgentDelegation.agent_id, Agent.key)
        .join(Agent, Agent.id == AgentDelegation.delegate_id)
        .where(AgentDelegation.agent_id.in_(agent_ids))
    )
    out: dict[int, list[str]] = {i: [] for i in agent_ids}
    for agent_id, key in rows:
        out[agent_id].append(key)
    return out


async def _out(session: AsyncSession, agent: Agent) -> AgentOut:
    return to_out(agent, (await delegate_keys(session, [agent.id]))[agent.id])


async def _get(session: AsyncSession, agent_id: int) -> Agent:
    agent = await session.get(Agent, agent_id)
    if agent is None:
        raise not_found("agent")
    return agent


async def _set_delegates(session: AsyncSession, agent: Agent, keys: list[str]) -> None:
    keys = list(dict.fromkeys(keys))
    if agent.key in keys:
        raise bad_request("an agent cannot delegate to itself")
    rows = (await session.scalars(select(Agent).where(Agent.key.in_(keys)))).all() if keys else []
    missing = set(keys) - {a.key for a in rows}
    if missing:
        raise bad_request(f"unknown agent key(s) in can_delegate_to: {', '.join(sorted(missing))}")
    await session.execute(delete(AgentDelegation).where(AgentDelegation.agent_id == agent.id))
    for d in rows:
        session.add(AgentDelegation(agent_id=agent.id, delegate_id=d.id))


async def _reload(session: AsyncSession, agent: Agent) -> AgentOut:
    await session.commit()
    await session.refresh(agent)
    return await _out(session, agent)


@router.get("", response_model=list[AgentOut])
async def list_agents(session: AsyncSession = Depends(get_session)) -> list[AgentOut]:
    agents = (await session.scalars(select(Agent).order_by(Agent.id))).all()
    keys = await delegate_keys(session, [a.id for a in agents])
    return [to_out(a, keys[a.id]) for a in agents]


@router.post("", response_model=AgentOut, status_code=status.HTTP_201_CREATED)
async def create_agent(body: AgentCreate, session: AsyncSession = Depends(get_session)) -> AgentOut:
    if await session.scalar(select(Agent.id).where(Agent.key == body.key)):
        raise conflict(f"agent key '{body.key}' already exists")
    agent = Agent(
        **body.model_dump(exclude={"can_delegate_to"}),
        is_seed=False,
        prompt_customized=True,
    )
    session.add(agent)
    await session.flush()
    await _set_delegates(session, agent, body.can_delegate_to)
    return await _reload(session, agent)


@router.get("/{agent_id}", response_model=AgentOut)
async def get_agent(agent_id: int, session: AsyncSession = Depends(get_session)) -> AgentOut:
    return await _out(session, await _get(session, agent_id))


@router.patch("/{agent_id}", response_model=AgentOut)
async def update_agent(
    agent_id: int, body: AgentUpdate, session: AsyncSession = Depends(get_session)
) -> AgentOut:
    agent = await _get(session, agent_id)
    data = body.model_dump(exclude_unset=True)
    delegates = data.pop("can_delegate_to", None)

    allowed = data.get("allowed_models") or agent.allowed_models
    default = data.get("default_model") or agent.default_model
    if default not in allowed:
        raise bad_request("default_model must be one of allowed_models")

    if "system_prompt" in data and data["system_prompt"] != agent.system_prompt:
        agent.prompt_customized = True

    nullable = {"max_cost_per_task_usd"}
    for field, value in data.items():
        if value is None and field not in nullable:
            continue
        setattr(agent, field, value)

    if delegates is not None:
        await _set_delegates(session, agent, delegates)
    return await _reload(session, agent)


@router.post("/{agent_id}/reset-prompt", response_model=AgentOut)
async def reset_prompt(agent_id: int, session: AsyncSession = Depends(get_session)) -> AgentOut:
    """Restore the seed system prompt of a seed agent."""
    agent = await _get(session, agent_id)
    if not agent.is_seed:
        raise bad_request("only seed agents have a default prompt")
    agent.system_prompt = load_prompt(agent.key)
    agent.prompt_version = SEED_PROMPT_VERSION
    agent.prompt_customized = False
    return await _reload(session, agent)


@router.delete("/{agent_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_agent(agent_id: int, session: AsyncSession = Depends(get_session)) -> Response:
    agent = await _get(session, agent_id)
    if agent.is_seed:
        raise conflict("seed agents cannot be deleted; disable them instead")
    await session.delete(agent)
    await session.commit()
    return Response(status_code=status.HTTP_204_NO_CONTENT)
