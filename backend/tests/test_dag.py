from app.core.dag import deps_satisfied, find_cycle
from app.db.enums import TaskStatus as S


def test_no_cycle():
    assert find_cycle({1: [], 2: [1], 3: [1, 2], 4: [3]}) is None


def test_self_and_long_cycles():
    assert find_cycle({1: [1]}) == [1, 1]
    cycle = find_cycle({1: [2], 2: [3], 3: [1], 4: []})
    assert cycle is not None and cycle[0] == cycle[-1] and set(cycle) == {1, 2, 3}


def test_cycle_through_node_without_own_entry_is_not_reported():
    assert find_cycle({1: [2]}) is None  # 2 has no edges


def test_deep_chain_does_not_recurse():
    chain = {i: [i - 1] for i in range(1, 5000)}
    assert find_cycle(chain) is None


def test_readiness():
    assert deps_satisfied([])
    assert deps_satisfied([S.DONE, S.DONE])
    assert not deps_satisfied([S.DONE, S.REVIEW])
    assert not deps_satisfied([S.CANCELLED])  # a cancelled dependency never unblocks
