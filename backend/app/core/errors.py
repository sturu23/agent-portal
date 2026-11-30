"""Domain errors raised by app.core; routers map them to HTTP responses."""


class DomainError(Exception):
    """Base class. `str(e)` is safe to show to the user."""


class Invalid(DomainError):
    """The request is not valid for the current state (HTTP 422)."""


class Conflict(DomainError):
    """The request conflicts with existing data (HTTP 409)."""

    def __init__(self, msg: str, existing_id: int | None = None) -> None:
        super().__init__(msg)
        self.existing_id = existing_id


class NotFound(DomainError):
    """A referenced object does not exist (HTTP 404)."""
