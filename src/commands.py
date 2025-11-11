# commands.py
from __future__ import annotations
from typing import Tuple, Optional
from board import Board, FlipError

def look(board: Board, player: str) -> Tuple[str, int]:
    return board.look(player)

def flip(board: Board, player: str, row: int, col: int) -> Tuple[str, int]:
    return board.flip(player, row, col)

def map(board: Board, player: str, src: str, dst: str) -> Tuple[str, int]:
    changed, ver = board.replace_all(src, dst)
    state = board.render_for(player)
    return state, ver

def watch(board: Board, player: str, since: Optional[int], timeout_sec: Optional[float]) -> Tuple[bool, str, int]:
    changed, ver = board.watch_blocking(since, timeout_sec)
    if not changed:
        return False, "", ver
    state = board.render_for(player)
    return True, state, ver
