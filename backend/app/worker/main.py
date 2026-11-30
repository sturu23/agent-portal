"""Worker process entry point: `python -m app.worker.main`.

Phase 1 stub: verifies DB connectivity, then idles with a heartbeat so start/stop
scripts can manage it. The scheduler, queue and providers arrive in Phase 2.
All worker state lives in Postgres, so a hard stop is always safe: on the next start
unfinished runs are recovered from the DB (lease expiry).
"""

import asyncio
import contextlib
import logging
import signal

from sqlalchemy import text

from app.config import get_settings
from app.db.session import dispose_engine, get_engine

log = logging.getLogger("worker")
HEARTBEAT_S = 30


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
    log.info("worker started (Phase 1 stub: no task execution yet)")
    try:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=HEARTBEAT_S)
            except TimeoutError:
                log.debug("heartbeat")
    finally:
        await dispose_engine()
        log.info("worker stopped")


if __name__ == "__main__":
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(main())
