from fastapi import HTTPException

from app.api.errors import bad_request, conflict, not_found
from app.core.errors import Conflict, NotFound


def http_error(e: Exception) -> HTTPException:
    """Map app.core domain errors (and invalid status transitions) to HTTP errors."""
    if isinstance(e, NotFound):
        return not_found(str(e))
    if isinstance(e, Conflict):
        return conflict(str(e))
    return bad_request(str(e))
