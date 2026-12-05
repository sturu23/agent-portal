"""Worker process entry point: `python -m app.worker.main`.

Pulls ready tasks from the Redis queue (rebuilt from Postgres each tick) and runs them with
the Claude Code CLI. All state lives in Postgres, so a hard stop is always safe: on the next
start, interrupted runs are failed and their tasks re-queued.
"""

import asyncio
import contextlib
import logging
import signal

from sqlalchemy import text

from app.config import get_settings
from app.core.providers.claude_code import ClaudeCodeProvider
from app.core.providers.cli_status import find_claude
from app.core.redis import close_redis
from app.db.session import dispose_engine, get_engine, get_sessionmaker
from app.worker.engine import ProviderUnavailable, Worker

log = logging.getLogger("worker")
POLL_S = 2.0


def claude_provider() -> ClaudeCodeProvider:
    path = find_claude(get_settings().claude_bin or None)
    if path is None:
        raise ProviderUnavailable("Claude Code CLI not found (set CLAUDE_BIN or add it to PATH)")
    return ClaudeCodeProvider([path])


def api_provider() -> ClaudeCodeProvider:
    """API fallback: the same CLI billed to ANTHROPIC_API_KEY (used only when enabled)."""
    path = find_claude(get_settings().claude_bin or None)
    if path is None:
        raise ProviderUnavailable("Claude Code CLI not found (set CLAUDE_BIN or add it to PATH)")
    return ClaudeCodeProvider([path], api_key=get_settings().anthropic_api_key)


async def main() -> None:
    logging.basicConfig(
        level=get_settings().log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    stop = asyncio.Event()
    for sig in (signal.SIGINT, signal.SIGTERM):
        # Not supported on Windows: there we rely on KeyboardInterrupt / process kill.
        with contextlib.suppress(NotImplementedError):
            asyncio.get_running_loop().add_signal_handler(sig, stop.set)

    async with get_engine().connect() as conn:
        await conn.execute(text("SELECT 1"))
    worker = Worker(claude_provider, get_sessionmaker(), api_provider_factory=api_provider)
    recovered = await worker.startup()
    log.info("worker started%s", f" (recovered runs {recovered})" if recovered else "")
    try:
        while not stop.is_set():
            try:
                await worker.tick()
            except Exception:
                log.exception("tick failed")
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(stop.wait(), timeout=POLL_S)
    finally:
        await worker.shutdown()
        await close_redis()
        await dispose_engine()
        log.info("worker stopped")


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
