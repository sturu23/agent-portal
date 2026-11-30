from redis.asyncio import Redis

from app.config import get_settings

_redis: Redis | None = None


def get_redis() -> Redis:
    global _redis
    if _redis is None:
        _redis = Redis.from_url(
            get_settings().redis_url,
            decode_responses=True,
            socket_connect_timeout=2,
            socket_timeout=5,
        )
    return _redis


def new_pubsub_client() -> Redis:
    """A separate connection for long-lived subscriptions (no read timeout). Caller closes it."""
    return Redis.from_url(get_settings().redis_url, decode_responses=True, socket_connect_timeout=2)


def set_redis(client: Redis | None) -> None:
    """Swap the client (tests use a fake)."""
    global _redis
    _redis = client


async def close_redis() -> None:
    global _redis
    if _redis is not None:
        await _redis.aclose()
    _redis = None
