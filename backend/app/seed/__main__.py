"""`python -m app.seed` — apply seed data (idempotent)."""

import asyncio

from app.db.session import dispose_engine, get_sessionmaker
from app.seed.runner import seed


async def main() -> None:
    async with get_sessionmaker()() as session:
        report = await seed(session)
    await dispose_engine()
    print(
        f"seed: agents+{len(report.agents_created)} prompts~{len(report.prompts_updated)} "
        f"settings+{len(report.settings_created)} accounts+{len(report.accounts_created)}"
    )


if __name__ == "__main__":
    asyncio.run(main())
