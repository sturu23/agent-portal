"""Task status machine. All status changes must go through `assert_transition`."""

from app.db.enums import TaskStatus as S


class InvalidTransition(ValueError):
    pass


# Terminal-ish states (blocked/failed) can be re-opened by the user (-> ready / backlog).
# Pipeline loops (Phase 3): checks/review/merge send work back to the developer (-> ready);
# a rebase onto a newer main re-runs checks (awaiting_approval -> checks); a blocked task
# resumes at the stage where it stopped (blocked -> checks / review / awaiting_approval).
TRANSITIONS: dict[S, frozenset[S]] = {
    S.BACKLOG: frozenset({S.READY, S.BLOCKED, S.CANCELLED}),
    S.READY: frozenset({S.IN_PROGRESS, S.BACKLOG, S.BLOCKED, S.CANCELLED}),
    S.IN_PROGRESS: frozenset(
        {S.CHECKS, S.REVIEW, S.AWAITING_APPROVAL, S.DONE, S.READY, S.BLOCKED, S.FAILED, S.CANCELLED}
    ),
    S.CHECKS: frozenset(
        {S.READY, S.IN_PROGRESS, S.REVIEW, S.AWAITING_APPROVAL, S.BLOCKED, S.FAILED, S.CANCELLED}
    ),
    S.REVIEW: frozenset(
        {S.READY, S.IN_PROGRESS, S.AWAITING_APPROVAL, S.BLOCKED, S.FAILED, S.CANCELLED}
    ),
    S.AWAITING_APPROVAL: frozenset(
        {S.DONE, S.READY, S.CHECKS, S.IN_PROGRESS, S.BLOCKED, S.CANCELLED}
    ),
    S.BLOCKED: frozenset(
        {
            S.READY,
            S.BACKLOG,
            S.IN_PROGRESS,
            S.CHECKS,
            S.REVIEW,
            S.AWAITING_APPROVAL,
            S.CANCELLED,
            S.FAILED,
        }
    ),
    S.FAILED: frozenset({S.READY, S.BACKLOG, S.CANCELLED}),
    S.DONE: frozenset(),
    S.CANCELLED: frozenset({S.BACKLOG}),
}

ACTIVE = frozenset({S.IN_PROGRESS, S.CHECKS, S.REVIEW})
OPEN = frozenset(set(S) - {S.DONE, S.CANCELLED})


def can_transition(current: S, target: S) -> bool:
    return target in TRANSITIONS[current]


def assert_transition(current: S, target: S) -> None:
    if not can_transition(current, target):
        raise InvalidTransition(f"Task cannot move from '{current}' to '{target}'")
