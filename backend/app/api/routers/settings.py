from typing import Any

from fastapi import APIRouter, Body, Depends
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.api.errors import bad_request, not_found
from app.config import get_settings
from app.core.events import commit, emit
from app.db.models import Setting
from app.seed.data import DEFAULT_SETTINGS

router = APIRouter(prefix="/settings", tags=["settings"])


@router.get("", response_model=dict[str, Any])
async def get_all(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    rows = (await session.scalars(select(Setting))).all()
    return {r.key: r.value for r in rows}


@router.get("/effective-budgets", response_model=dict[str, Any])
async def effective_budgets(session: AsyncSession = Depends(get_session)) -> dict[str, Any]:
    """Budgets after applying .env defaults where Settings leave them null."""
    env = get_settings()
    row = await session.get(Setting, "budgets")
    value = (row.value if row else {}) or {}
    return {
        "daily_token_budget": value.get("daily_token_budget") or env.daily_token_budget,
        "daily_opus_token_budget": value.get("daily_opus_token_budget")
        or env.daily_opus_token_budget,
    }


@router.put("/{key}", response_model=dict[str, Any])
async def put_setting(
    key: str, value: Any = Body(...), session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    if key not in DEFAULT_SETTINGS:
        raise not_found(f"setting '{key}'")
    default = DEFAULT_SETTINGS[key]
    if isinstance(default, dict) and not isinstance(value, dict):
        raise bad_request(f"setting '{key}' must be an object")
    row = await session.get(Setting, key)
    if row is None:
        row = Setting(key=key, value=value)
        session.add(row)
    else:
        row.value = value
    emit(
        session,
        "setting.updated",
        actor="user",
        message=f"Setting '{key}' updated",
        data={"key": key},
    )
    await commit(session)
    return {key: row.value}
