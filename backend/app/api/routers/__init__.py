from fastapi import APIRouter

from app.api.routers import accounts, agents, events, projects, settings, tasks


def register(api: APIRouter) -> None:
    """Attach all feature routers to the /api router."""
    for module in (projects, tasks, agents, settings, accounts, events):
        api.include_router(module.router)
