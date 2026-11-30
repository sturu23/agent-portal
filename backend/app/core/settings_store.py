"""Runtime settings (DB `settings` table) merged over seed defaults.

Seeding only inserts missing top-level keys, so sub-keys added in later versions are
filled in from DEFAULT_SETTINGS here.
"""

from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.db.models import Setting
from app.seed.data import DEFAULT_SETTINGS


async def get_setting(session: AsyncSession, key: str) -> dict[str, Any]:
    default = DEFAULT_SETTINGS.get(key, {})
    row = await session.get(Setting, key)
    stored = row.value if row is not None and isinstance(row.value, dict) else {}
    return {**default, **stored} if isinstance(default, dict) else stored


async def set_setting(session: AsyncSession, key: str, value: dict[str, Any]) -> None:
    """Write a setting (caller emits the event and commits)."""
    row = await session.get(Setting, key)
    if row is None:
        session.add(Setting(key=key, value=value))
    else:
        row.value = value


async def effective_budgets(session: AsyncSession) -> dict[str, int]:
    """Budgets after applying .env defaults where Settings leave them null."""
    env = get_settings()
    value = await get_setting(session, "budgets")
    return {
        "daily_token_budget": value.get("daily_token_budget") or env.daily_token_budget,
        "daily_opus_token_budget": value.get("daily_opus_token_budget")
        or env.daily_opus_token_budget,
    }
