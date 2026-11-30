from fastapi import APIRouter


def register(api: APIRouter) -> None:
    """Attach all feature routers to the /api router."""
