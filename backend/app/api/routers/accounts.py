from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_session
from app.config import get_settings
from app.core.providers.cli_status import cli_status_cache
from app.db.enums import AccountStatus, ProviderKind
from app.db.models import Account

router = APIRouter(prefix="/accounts", tags=["accounts"])


class AccountOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    provider: ProviderKind
    label: str
    is_active: bool
    status: AccountStatus
    limit_reset_at: datetime | None
    last_checked_at: datetime | None


class ClaudeCodeStatusOut(BaseModel):
    installed: bool
    path: str | None
    version: str | None
    logged_in: bool
    auth_method: str | None
    login_expires_at: str | None
    subscription_type: str | None
    status: AccountStatus
    error: str | None
    checked_at: str
    limit_reset_at: datetime | None
    max_parallel_runs: int


class ApiKeyStatusOut(BaseModel):
    configured: bool


@router.get("", response_model=list[AccountOut])
async def list_accounts(session: AsyncSession = Depends(get_session)) -> list[Account]:
    return list((await session.scalars(select(Account).order_by(Account.id))).all())


@router.get("/claude-code", response_model=ClaudeCodeStatusOut)
async def claude_code_status(
    refresh: bool = False, session: AsyncSession = Depends(get_session)
) -> dict[str, Any]:
    settings = get_settings()
    st = await cli_status_cache.get(settings.claude_bin or None, refresh=refresh)

    account = await session.scalar(
        select(Account).where(Account.provider == ProviderKind.CLAUDE_CODE).order_by(Account.id)
    )
    limit_reset_at = None
    if account is not None:
        limited = (
            account.status == AccountStatus.LIMITED
            and account.limit_reset_at is not None
            and account.limit_reset_at > datetime.now(UTC)
        )
        # A usage limit (set by the worker in Phase 2) wins over a healthy CLI check.
        account.status = AccountStatus.LIMITED if limited else st.status
        account.last_checked_at = datetime.now(UTC)
        # Merge: the worker keeps the latest Claude usage (5-hour / 7-day) in meta["usage"].
        account.meta = {
            **(account.meta or {}),
            "version": st.version,
            "auth_method": st.auth_method,
        }
        limit_reset_at = account.limit_reset_at if limited else None
        await session.commit()

    return {
        **st.to_dict(),
        "status": account.status if account else st.status,
        "limit_reset_at": limit_reset_at,
        "max_parallel_runs": settings.claude_max_parallel_runs,
    }


@router.get("/api-key", response_model=ApiKeyStatusOut)
async def api_key_status() -> dict[str, bool]:
    """Only reports whether a key is configured; never returns the key."""
    return {"configured": bool(get_settings().anthropic_api_key.strip())}
