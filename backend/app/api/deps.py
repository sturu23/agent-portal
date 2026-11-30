from collections.abc import AsyncIterator
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.session import get_sessionmaker


async def get_session() -> AsyncIterator[AsyncSession]:
    async with get_sessionmaker()() as session:
        yield session


@dataclass(frozen=True)
class CurrentUser:
    id: str
    name: str


LOCAL_USER = CurrentUser(id="local", name="me")


async def get_current_user() -> CurrentUser:
    """Auth seam. Single local user for now; replace with real auth when moving to a server."""
    return LOCAL_USER
