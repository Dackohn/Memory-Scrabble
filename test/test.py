import pytest
import threading
import time
import sys, os

# ensure src is importable
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), '..', 'src')))
from board import Board, Card, FlipError


# ---------- helpers ----------
def make_simple_board():
    """2x2 test board with predictable layout"""
    grid = [
        [Card("A"), Card("B")],
        [Card("A"), Card("B")],
    ]
    return Board(2, 2, grid)


# ---------- basic flip rules ----------

def test_first_flip_turns_face_up_and_controls():
    b = make_simple_board()
    state, v = b.flip("P1", 0, 0)
    assert "my A" in state
    assert v == b.version


def test_flip_out_of_bounds_raises():
    b = make_simple_board()
    with pytest.raises(FlipError):
        b.flip("P1", 5, 5)


def test_flip_removed_card_raises():
    b = make_simple_board()
    b._set((0, 0), None)
    with pytest.raises(FlipError):
        b.flip("P1", 0, 0)


def test_second_flip_match_removes_on_next_first():
    b = make_simple_board()
    b.flip("P1", 0, 0)
    b.flip("P1", 1, 0)
    state, v1 = b.look("P1")
    assert "my A" in state  # Both exist and are face-up
    # Next first flip triggers removal
    b.flip("P1", 0, 1)
    state, v2 = b.look("P1")
    assert "none" in state  # Removed
    assert v2 > v1


def test_second_flip_mismatch_turns_back_down_next_first():
    b = make_simple_board()
    b.flip("P1", 0, 0)
    b.flip("P1", 0, 1)
    state, _ = b.look("P1")
    assert "up B" in state or "my B" in state
    # Next first flip flips them back down
    b.flip("P1", 1, 0)
    state, _ = b.look("P1")
    assert "down" in state


def test_second_flip_on_none_releases_first_control():
    b = make_simple_board()
    b._set((1, 1), None)
    b.flip("P1", 0, 0)
    with pytest.raises(FlipError):
        b.flip("P1", 1, 1)
    controlled = b._controlled_by("P1")
    assert controlled == []


def test_second_flip_on_controlled_card_of_enemy():
    b = make_simple_board()
    b.flip("P1", 0, 0)
    b.flip("P2", 1, 1)
    b._get((1, 1)).controller = "P2"
    # safely notify watchers
    with b._cv:
        b._notify_state_change()
    with pytest.raises(FlipError):
        b.flip("P1", 1, 1)


def test_second_flip_same_card_twice_relaxes_control():
    b = make_simple_board()
    b.flip("P1", 0, 0)
    with pytest.raises(FlipError):
        b.flip("P1", 0, 0)
    controlled = b._controlled_by("P1")
    assert controlled == []


# ---------- replace_all ----------

def test_replace_all_changes_values_atomically():
    b = make_simple_board()
    changed, _ = b.replace_all("A", "Z")
    assert changed
    # check internal card values, not visible state
    values = [b._get((r, c)).value for r in range(2) for c in range(2) if b._get((r, c))]
    assert all(v in ("B", "Z") for v in values)
    assert any(v == "Z" for v in values)


def test_replace_no_change_does_not_increment_version():
    b = make_simple_board()
    v1 = b.version
    changed, v2 = b.replace_all("A", "A")
    assert not changed
    assert v1 == v2


# ---------- watch / version ----------

def test_watch_blocks_until_change():
    b = make_simple_board()
    def waiter():
        return b.watch_blocking(b.version, 0.3)
    t = threading.Thread(target=waiter)
    t.start()
    time.sleep(0.1)
    b.flip("P1", 0, 0)
    t.join(timeout=1)
    assert not t.is_alive()


def test_watch_with_since_version_returns_immediately_if_newer():
    b = make_simple_board()
    b.flip("P1", 0, 0)
    ok, v = b.watch_blocking(b.version - 1, 0.1)
    assert ok
    assert v == b.version


def test_watch_with_since_version_times_out():
    b = make_simple_board()
    ok, v = b.watch_blocking(b.version, 0.1)
    assert not ok
    assert v == b.version


# ---------- concurrency / fairness ----------

def test_concurrent_flips_do_not_crash():
    b = make_simple_board()
    def worker(pid):
        for _ in range(50):
            try:
                r = _ % 2
                c = _ % 2
                b.flip(pid, r, c)
            except FlipError:
                pass

    threads = [threading.Thread(target=worker, args=(f"P{i}",)) for i in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=5)
    assert all(not t.is_alive() for t in threads)


def test_fifo_fairness_queue_behavior():
    """When multiple players wait for the same card, acquisition is FIFO."""
    b = make_simple_board()
    b.flip("P1", 0, 0)
    got = []

    def waiter(pid):
        try:
            b.flip(pid, 0, 0)
            got.append(pid)
        except FlipError:
            pass

    t2 = threading.Thread(target=waiter, args=("P2",))
    t3 = threading.Thread(target=waiter, args=("P3",))
    t2.start(); time.sleep(0.05)
    t3.start(); time.sleep(0.05)

    # safely release control from P1 and notify waiters
    with b._cv:
        b._control_set((0, 0), None)

    t2.join(timeout=1); t3.join(timeout=1)
    assert got and got[0] == "P2"


# ---------- serialization and large boards ----------

def test_serialization_grammar_valid():
    b = make_simple_board()
    s, _ = b.look("P1")
    assert s.startswith("2x2")
    assert "\n" in s


def test_large_board_integrity():
    grid = [[Card(str(r * 10 + c)) for c in range(10)] for r in range(10)]
    b = Board(10, 10, grid)
    state, v = b.look("P1")
    assert state.startswith("10x10")
    assert v == b.version


def test_map_concurrent_safe():
    """Concurrent map operations should interleave without crashing or blocking."""
    b = make_simple_board()

    def worker():
        for _ in range(20):
            b.replace_all("A", "Z")
            b.replace_all("Z", "A")

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=2)
    assert all(not t.is_alive() for t in threads)
    # Ensure final version advanced and board remains consistent
    b._checkRep()
    values = [b._get((r, c)).value for r in range(2) for c in range(2) if b._get((r, c))]
    assert all(v in ("A", "B", "Z") for v in values)

def test_map_preserves_matching_pairs_during_operation():
    """If two cards match before map, no player can see them mismatch mid-map."""
    b = make_simple_board()

    # Mark cards face-up for observation
    b.flip("P1", 0, 0)
    b.flip("P1", 1, 0)

    def f():
        # Interleave mapping while another thread observes
        for _ in range(10):
            b.replace_all("A", "Z")
            b.replace_all("Z", "A")

    t = threading.Thread(target=f)
    t.start()
    for _ in range(10):
        s, _ = b.look("P1")
        # any face-up identical values should always match
        lines = [line for line in s.splitlines() if "up" in line or "my" in line]
        symbols = [token.split()[-1] for token in lines if not token.startswith("2x2")]
        assert all(symbols.count(sym) != 1 for sym in set(symbols)), "pairwise inconsistency detected"
        time.sleep(0.01)
    t.join(timeout=2)
    b._checkRep()
