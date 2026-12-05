"""Test fixtures.

Tests run against the separate POSTGRES_TEST_DB (created by the compose init script).
The schema is created with the real Alembic migrations; each test starts from
truncated tables + fresh seed data. Redis is replaced by an in-memory fake.
"""

import os
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path

import httpx
import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.redis import set_redis
from app.db.base import Base
from app.db.session import dispose_engine, get_sessionmaker, init_engine
from app.seed.runner import seed

BACKEND = Path(__file__).resolve().parents[1]


class FakePubSub:
    def __init__(self) -> None:
        import asyncio

        self.channels: set[str] = set()
        self.queue: asyncio.Queue[dict] = asyncio.Queue()
        self.closed = False

    async def subscribe(self, *channels: str) -> None:
        self.channels.update(channels)

    async def unsubscribe(self, *channels: str) -> None:
        self.channels.difference_update(channels)

    async def get_message(self, ignore_subscribe_messages: bool = True, timeout: float = 0):  # noqa: ASYNC109 — mirrors redis-py
        import asyncio

        try:
            return await asyncio.wait_for(self.queue.get(), timeout)
        except TimeoutError:
            return None

    async def aclose(self) -> None:
        self.closed = True


class FakeRedis:
    def __init__(self) -> None:
        self.published: list[tuple[str, str]] = []
        self.fail = False
        self.kv: dict[str, str] = {}

    async def set(self, key: str, value: str, ex: int | None = None) -> bool:
        self.kv[key] = value
        return True

    async def get(self, key: str) -> str | None:
        return self.kv.get(key)

    async def delete(self, *keys: str) -> int:
        return sum(
            (self.kv.pop(k, None) is not None)
            or (self.zsets.pop(k, None) is not None)
            or (self.sets.pop(k, None) is not None)
            for k in keys
        )

    @property
    def sets(self) -> "dict[str, set[str]]":
        if not hasattr(self, "_sets"):
            self._sets: dict[str, set[str]] = {}
        return self._sets

    async def sadd(self, key: str, *members: str) -> int:
        self.sets.setdefault(key, set()).update(members)
        return len(members)

    async def sismember(self, key: str, member: str) -> bool:
        return member in self.sets.get(key, set())

    @property
    def zsets(self) -> dict[str, dict[str, float]]:
        if not hasattr(self, "_zsets"):
            self._zsets: dict[str, dict[str, float]] = {}
        return self._zsets

    async def zadd(self, key: str, mapping: dict[str, float]) -> int:
        self.zsets.setdefault(key, {}).update(mapping)
        return len(mapping)

    async def zpopmin(self, key: str, count: int = 1) -> list[tuple[str, float]]:
        z = self.zsets.get(key, {})
        out = sorted(z.items(), key=lambda kv: kv[1])[:count]
        for member, _ in out:
            del z[member]
        return out

    async def publish(self, channel: str, message: str) -> int:
        if self.fail:
            raise ConnectionError("redis down")
        self.published.append((channel, message))
        for sub in getattr(self, "_subs", []):
            if channel in sub.channels:
                sub.queue.put_nowait({"type": "message", "channel": channel, "data": message})
        return 1

    def pubsub(self) -> "FakePubSub":
        sub = FakePubSub()
        self.__dict__.setdefault("_subs", []).append(sub)
        return sub

    async def ping(self) -> bool:
        if self.fail:
            raise ConnectionError("redis down")
        return True

    async def aclose(self) -> None:
        pass


@pytest.fixture(scope="session")
def test_db_url() -> str:
    s = get_settings()
    if s.postgres_test_db == s.postgres_db:
        pytest.exit("POSTGRES_TEST_DB must differ from POSTGRES_DB", returncode=2)
    return s.database_url(s.postgres_test_db)


@pytest.fixture(scope="session", autouse=True)
async def _schema(test_db_url: str) -> AsyncIterator[None]:
    cfg = Config(str(BACKEND / "alembic.ini"))
    cfg.set_main_option("script_location", str(BACKEND / "alembic"))
    os.environ["ALEMBIC_DB_URL"] = test_db_url
    try:
        # env.py runs its own event loop, so run migrations outside this loop's thread.
        import asyncio

        await asyncio.to_thread(command.upgrade, cfg, "head")
    finally:
        os.environ.pop("ALEMBIC_DB_URL", None)
    init_engine(test_db_url)
    yield
    await dispose_engine()


@pytest.fixture
def fake_redis() -> AsyncIterator[FakeRedis]:
    fake = FakeRedis()
    set_redis(fake)  # type: ignore[arg-type]
    yield fake
    set_redis(None)


@pytest.fixture
async def session(fake_redis: FakeRedis, request) -> AsyncIterator[AsyncSession]:
    tables = ", ".join(f'"{t.name}"' for t in Base.metadata.sorted_tables)
    async with get_sessionmaker()() as s:
        await s.execute(text(f"TRUNCATE {tables} RESTART IDENTITY CASCADE"))
        await s.commit()
        await seed(s)
        # Most tests exercise the approval gates: autopilot (the product default) is off
        # unless a test is marked `autopilot`.
        if request.node.get_closest_marker("autopilot") is None:
            from app.db.models import Setting

            row = await s.get(Setting, "autopilot")
            row.value = {"enabled": False}
            await s.commit()
        yield s


@pytest.fixture
async def client(session: AsyncSession) -> AsyncIterator[httpx.AsyncClient]:
    from app.api.main import app

    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as c:
        yield c


def _git(cwd: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True)


@pytest.fixture
def git_repo(tmp_path: Path) -> Path:
    """A real git repo on branch `main` with one commit."""
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-b", "main")
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "test")
    (repo / "README.md").write_text("hi\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-m", "init")
    return repo
