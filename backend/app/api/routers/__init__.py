from fastapi import APIRouter

from app.api.routers import (
    accounts,
    agents,
    approvals,
    events,
    plans,
    projects,
    runs,
    settings,
    tasks,
    worker,
)


def register(api: APIRouter) -> None:
    """Attach all feature routers to the /api router."""
    for module in (
        projects,
        tasks,
        runs,
        worker,
        agents,
        settings,
        accounts,
        events,
        approvals,
        plans,
    ):
        api.include_router(module.router)
