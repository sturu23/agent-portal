from fastapi import APIRouter

from app.api.routers import (
    accounts,
    activity,
    agents,
    approvals,
    demos,
    events,
    knowledge,
    plans,
    projects,
    quick,
    runs,
    settings,
    tasks,
    usage,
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
        activity,
        demos,
        usage,
        quick,
        knowledge,
    ):
        api.include_router(module.router)
