from fastapi import APIRouter

from app.api.routers import accounts, agents, events, projects, settings


def register(api: APIRouter) -> None:
    """Attach all feature routers to the /api router."""
    for module in (projects, agents, settings, accounts, events):
        api.include_router(module.router)
