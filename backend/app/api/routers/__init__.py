from fastapi import APIRouter

from app.api.routers import accounts, agents, events, projects, runs, settings, tasks, worker


def register(api: APIRouter) -> None:
    """Attach all feature routers to the /api router."""
    for module in (projects, tasks, runs, worker, agents, settings, accounts, events):
        api.include_router(module.router)
