from __future__ import annotations
import re
import threading
from dataclasses import dataclass
from typing import Dict, List, Optional, Set, Tuple

Coord = Tuple[int, int]
PlayerID = str


class FlipError(Exception):
    """Raised when a flip violates the rules."""
    pass


@dataclass
class Card:
    value: str
    face_up: bool = False
    controller: Optional[PlayerID] = None  # who controls this card (if any)
    last_flipped_version: int = 0  # version when last flipped up


class Board:
    """
    Thread-safe Memory Scramble board implementation (MIT 6.102 PS4).

    Representation Invariants:
      • _rows > 0, _cols > 0
      • len(_grid) == _rows
      • len(_grid[r]) == _cols for each row
      • Controlled cards must always be face up
      • Each player controls at most two cards
      • last_flipped_version ≤ _version for all cards
      • All pending finish coordinates must be in bounds
      • Versions increase monotonically on visible changes
    """

    FILE_HEADER_RE = re.compile(r"^\s*(\d+)\s*x\s*(\d+)\s*$")

    def __init__(self, rows: int, cols: int, grid: List[List[Card]]):
        self._rows = rows
        self._cols = cols
        self._grid: List[List[Optional[Card]]] = grid
        self._lock = threading.RLock()
        self._cv = threading.Condition(self._lock)
        self._version = 0

        # player -> ("matched"|"nonmatch", set[Coord], version_recorded)
        self._pending_finish: Dict[PlayerID, Tuple[str, Set[Coord], int]] = {}

        # Per-cell FIFO wait queues for fairness
        self._wait_queues: Dict[Coord, List[PlayerID]] = {}

        self._checkRep()

    # ---------- construction ----------
    @staticmethod
    def parse_from_file(path: str) -> Board:
        with open(path, "r", encoding="utf-8") as f:
            lines = [ln.strip() for ln in f if ln.strip()]
        if not lines:
            raise ValueError("empty board file")
        m = Board.FILE_HEADER_RE.match(lines[0])
        if not m:
            raise ValueError(f"bad header line: {lines[0]!r}")
        rows, cols = int(m.group(1)), int(m.group(2))
        vals = lines[1:]
        if len(vals) != rows * cols:
            raise ValueError("card count mismatch")
        it = iter(vals)
        grid: List[List[Card]] = []
        for _ in range(rows):
            grid.append([Card(next(it)) for _ in range(cols)])
        return Board(rows, cols, grid)

    # ---------- helpers ----------
    def _notify_state_change(self) -> None:
        """Safely bump version and wake all waiters/watchers."""
        self._version += 1
        self._cv.notify_all()

    def _in_bounds(self, rc: Coord) -> bool:
        r, c = rc
        return 0 <= r < self._rows and 0 <= c < self._cols

    def _get(self, rc: Coord) -> Optional[Card]:
        r, c = rc
        return self._grid[r][c]

    def _set(self, rc: Coord, card: Optional[Card]) -> None:
        r, c = rc
        self._grid[r][c] = card

    def _controlled_by(self, player: PlayerID) -> List[Coord]:
        res: List[Coord] = []
        for r in range(self._rows):
            for c in range(self._cols):
                card = self._grid[r][c]
                if card and card.controller == player:
                    res.append((r, c))
        return res

    def _render_for(self, player: PlayerID) -> str:
        parts = [f"{self._rows}x{self._cols}"]
        for r in range(self._rows):
            for c in range(self._cols):
                card = self._grid[r][c]
                if card is None:
                    parts.append("none")
                elif not card.face_up:
                    parts.append("down")
                elif card.controller == player:
                    parts.append(f"my {card.value}")
                else:
                    parts.append(f"up {card.value}")
        return "\n".join(parts) + "\n"

    def _control_set(self, rc: Coord, new_controller: Optional[PlayerID]) -> None:
        """Assign or release controller; treat as visible change."""
        card = self._get(rc)
        if card is None:
            return
        if card.controller == new_controller:
            return
        card.controller = new_controller
        self._version += 1
        self._cv.notify_all()
        self._checkRep()

    # ---------- deferred outcome handling ----------
    def _finish_if_needed_for_new_first(self, player: PlayerID, current_controlled: int) -> None:
        if player not in self._pending_finish or current_controlled == 1:
            return

        outcome, coords, recorded_ver = self._pending_finish.pop(player)
        changed = False

        if outcome == "matched":
            for rc in coords:
                if self._in_bounds(rc) and self._get(rc) is not None:
                    self._set(rc, None)
                    changed = True

        elif outcome == "nonmatch":
            for rc in coords:
                if not self._in_bounds(rc):
                    continue
                card = self._get(rc)
                if (
                    card is not None
                    and card.face_up
                    and card.controller is None
                    and card.last_flipped_version <= recorded_ver
                ):
                    card.face_up = False
                    changed = True

        if changed:
            self._notify_state_change()
        self._checkRep()

    # ---------- public API ----------
    def look(self, player: PlayerID) -> Tuple[str, int]:
        with self._lock:
            return self._render_for(player), self._version

    def flip(self, player: PlayerID, row: int, col: int) -> Tuple[str, int]:
        target: Coord = (row, col)
        if not self._in_bounds(target):
            raise FlipError("out of bounds")

        with self._cv:
            controlled = self._controlled_by(player)
            self._finish_if_needed_for_new_first(player, len(controlled))
            controlled = self._controlled_by(player)

            card = self._get(target)
            if card is None:
                if len(controlled) == 1:
                    first_rc = controlled[0]
                    self._control_set(first_rc, None)
                    self._pending_finish[player] = ("nonmatch", {first_rc}, self._version)
                raise FlipError("no card at that position")

            # SECOND CARD
            if len(controlled) == 1:
                first_rc = controlled[0]
                first = self._get(first_rc)

                if target == first_rc:
                    self._control_set(first_rc, None)
                    self._pending_finish[player] = ("nonmatch", {first_rc}, self._version)
                    self._checkRep()
                    raise FlipError("cannot select the same card twice")

                if card.controller is not None and card.controller != player:
                    self._control_set(first_rc, None)
                    self._pending_finish[player] = ("nonmatch", {first_rc}, self._version)
                    self._checkRep()
                    raise FlipError("second card is controlled")

                if not card.face_up:
                    card.face_up = True
                    self._version += 1
                    card.last_flipped_version = self._version
                    self._cv.notify_all()

                if first and card and first is not card:
                    if first.value == card.value:
                        self._control_set(first_rc, player)
                        self._control_set(target, player)
                        self._pending_finish[player] = ("matched", {first_rc, target}, self._version)
                    else:
                        self._control_set(first_rc, None)
                        self._control_set(target, None)
                        self._pending_finish[player] = ("nonmatch", {first_rc, target}, self._version)

                self._checkRep()
                return self._render_for(player), self._version

            # FIRST CARD
            q = self._wait_queues.setdefault(target, [])

            def must_wait_now() -> bool:
                c = self._get(target)
                if c is None:
                    return False
                if c.controller is not None and c.controller != player:
                    return True
                if q and q[0] != player:
                    return True
                return False

            if must_wait_now():
                if player not in q:
                    q.append(player)
                while True:
                    self._cv.wait()
                    c = self._get(target)
                    if c is None:
                        raise FlipError("no card at that position")
                    if c.controller is None:
                        if q and q[0] == player:
                            q.pop(0)
                            break
                        if not q:
                            break

            card = self._get(target)
            if card is None:
                raise FlipError("no card at that position")

            if not card.face_up:
                card.face_up = True
                self._version += 1
                card.last_flipped_version = self._version
                self._cv.notify_all()

            self._control_set(target, player)
            self._checkRep()
            return self._render_for(player), self._version

    def replace_all(self, src: str, dst: str) -> Tuple[bool, int]:
        with self._cv:
            changed = False
            if src != dst:
                for r in range(self._rows):
                    for c in range(self._cols):
                        card = self._grid[r][c]
                        if card and card.value == src:
                            card.value = dst
                            changed = True
            if changed:
                self._version += 1
                self._cv.notify_all()
            self._checkRep()
            return changed, self._version

    def watch_blocking(self, since_version: Optional[int], timeout_sec: Optional[float]) -> Tuple[bool, int]:
        with self._cv:
            if since_version is None:
                start = self._version
                self._cv.wait_for(lambda: self._version != start, timeout=timeout_sec)
                return True, self._version
            if self._version > since_version:
                return True, self._version
            self._cv.wait_for(lambda: self._version > since_version, timeout=timeout_sec)
            return (self._version > since_version), self._version

    # ---------- invariant checking ----------
    def _checkRep(self) -> None:
        """Representation invariant enforcement."""
        assert self._rows > 0 and self._cols > 0
        assert len(self._grid) == self._rows, "row count mismatch"
        for r, row in enumerate(self._grid):
            assert len(row) == self._cols, f"col count mismatch at row {r}"
            for c, card in enumerate(row):
                if card is not None:
                    if card.controller is not None:
                        assert card.face_up, f"controlled card {r,c} is face down"
                    assert card.last_flipped_version <= self._version, (
                        f"future flip version {card.last_flipped_version}>{self._version}"
                    )

        # Each player controls <= 2 cards
        players = {card.controller for row in self._grid for card in row if card and card.controller}
        for p in players:
            controlled = self._controlled_by(p)
            assert len(controlled) <= 2, f"player {p} controls {len(controlled)} cards"

        for pid, (outcome, coords, ver) in self._pending_finish.items():
            assert outcome in ("matched", "nonmatch"), f"invalid outcome for {pid}"
            assert all(self._in_bounds(rc) for rc in coords), f"invalid coords for {pid}"
            assert ver <= self._version, "pending version > current version"

    # ---------- convenience ----------
    def render_for(self, player: PlayerID) -> str:
        with self._lock:
            return self._render_for(player)

    @property
    def version(self) -> int:
        with self._lock:
            return self._version
