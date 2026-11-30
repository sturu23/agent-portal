import logging
from contextlib import asynccontextmanager

from fastapi import APIRouter, Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.api.deps import get_current_user
from app.config import get_settings
from app.core.redis import close_redis, get_redis
from app.db.session import dispose_engine, get_engine


@asynccontextmanager
async def lifespan(app: FastAPI):
    logging.basicConfig(level=get_settings().log_level)
    yield
    await close_redis()
    await dispose_engine()


def create_app() -> FastAPI:
    settings = get_settings()
    app = FastAPI(title="Agent Portal API", version="0.1.0", lifespan=lifespan)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    @app.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        result = {"api": "ok", "db": "ok", "redis": "ok"}
        try:
            async with get_engine().connect() as conn:
                await conn.execute(text("SELECT 1"))
        except Exception as e:  # noqa: BLE001
            result["db"] = f"error: {type(e).__name__}"
        try:
            await get_redis().ping()
        except Exception as e:  # noqa: BLE001
            result["redis"] = f"error: {type(e).__name__}"
        return result

    api = APIRouter(prefix="/api", dependencies=[Depends(get_current_user)])
    # Routers are registered in app.api.routers (added in later steps).
    from app.api.routers import register

    register(api)
    app.include_router(api)
    return app


app = create_app()
