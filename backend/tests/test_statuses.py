import pytest

from app.core.statuses import (
    ACTIVE,
    TRANSITIONS,
    InvalidTransition,
    assert_transition,
    can_transition,
)
from app.db.enums import TaskStatus as S


def test_every_status_has_an_entry():
    assert set(TRANSITIONS) == set(S)


def test_no_self_transitions():
    for status, targets in TRANSITIONS.items():
        assert status not in targets


def test_done_is_terminal():
    assert TRANSITIONS[S.DONE] == frozenset()


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (S.BACKLOG, S.READY),
        (S.READY, S.IN_PROGRESS),
        (S.IN_PROGRESS, S.CHECKS),
        (S.CHECKS, S.IN_PROGRESS),  # checks failed -> back to developer
        (S.CHECKS, S.REVIEW),
        (S.REVIEW, S.IN_PROGRESS),  # review rejected
        (S.REVIEW, S.AWAITING_APPROVAL),
        (S.AWAITING_APPROVAL, S.DONE),
        (S.BLOCKED, S.READY),  # user unblocks
        (S.FAILED, S.READY),  # user retries
    ],
)
def test_happy_and_loop_paths_allowed(src, dst):
    assert can_transition(src, dst)
    assert_transition(src, dst)


@pytest.mark.parametrize(
    ("src", "dst"),
    [
        (S.BACKLOG, S.IN_PROGRESS),  # must become ready first
        (S.BACKLOG, S.DONE),
        (S.READY, S.DONE),
        (S.CHECKS, S.DONE),  # merge only via approval gate
        (S.REVIEW, S.DONE),
        (S.DONE, S.READY),
        (S.CANCELLED, S.READY),
    ],
)
def test_illegal_transitions_rejected(src, dst):
    assert not can_transition(src, dst)
    with pytest.raises(InvalidTransition):
        assert_transition(src, dst)


def test_every_non_terminal_status_can_be_cancelled():
    for status in set(S) - {S.DONE, S.CANCELLED}:
        assert can_transition(status, S.CANCELLED), status


def test_active_statuses_can_block():
    for status in ACTIVE:
        assert can_transition(status, S.BLOCKED)
