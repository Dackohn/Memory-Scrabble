# simulation.py
"""
HTTP-based concurrent fuzz tester for the Memory Scramble server.

- Discovers board size via /look/<player>
- 4 concurrent players: P1..P4
- 100 random moves each
- Random sleep between moves: 0.0001s..0.002s (0.1ms..2ms)
- No shuffling (server controls board; we just flip randomly)
- Logs every move & result to simulation_log.txt
- Validates 200 responses for board-state grammar and dimensions
- Uses ETag from responses (if present) for version logging

Usage:
    python simulation.py 8080
    python simulation.py 127.0.0.1 8080

Requires:
    - Running server exposing /look/:player and /flip/:player/:r,:c
    - Python 3.9+
    - 'requests' library: pip install requests
"""

import sys
import threading
import time
import random
import re
from typing import Tuple, Optional

try:
    import requests
except ImportError:
    print("This script requires the 'requests' package. Install with: pip install requests")
    sys.exit(2)

LOG_FILE = "simulation_log.txt"
LOG_LOCK = threading.Lock()


def log_line(msg: str) -> None:
    with LOG_LOCK:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(msg + "\n")


def parse_board_state(text: str) -> Tuple[Optional[Tuple[int, int]], Optional[str]]:
    """
    Parse board text into (rows, cols). Returns ((rows, cols), error) where error is None on success.
    """
    if not text:
        return None, "empty body"
    lines = [ln.rstrip("\r") for ln in text.split("\n") if ln.strip() != ""]
    if not lines:
        return None, "no lines"
    # header like "4x4"
    m = re.match(r"^\s*(\d+)\s*x\s*(\d+)\s*$", lines[0])
    if not m:
        return None, f"bad header: {lines[0]!r}"
    try:
        rows, cols = int(m.group(1)), int(m.group(2))
    except ValueError:
        return None, f"header parse int failed: {lines[0]!r}"
    # we don't validate cell count here; that depends on expected rows*cols
    return (rows, cols), None


def validate_board_state(text: str, expect_rows: int, expect_cols: int) -> Tuple[bool, str]:
    """
    Validate the board-state grammar against expected dimensions.
    """
    if text is None:
        return False, "no body"
    # split & keep non-empty lines
    lines = [ln.strip() for ln in text.splitlines() if ln.strip() != ""]
    if not lines:
        return False, "empty state"
    # header
    if lines[0] != f"{expect_rows}x{expect_cols}":
        return False, f"header mismatch: got {lines[0]!r}, expect {expect_rows}x{expect_cols}"
    cells = lines[1:]
    expected_cells = expect_rows * expect_cols
    if len(cells) != expected_cells:
        return False, f"cell count {len(cells)} != expected {expected_cells}"
    # token check
    token_re = re.compile(r"^(none|down|up\s+\S+|my\s+\S+)$")
    for idx, cell in enumerate(cells):
        if token_re.match(cell) is None:
            return False, f"invalid cell token at index {idx}: {cell!r}"
    return True, "ok"


def get_board_size(base_url: str, player: str) -> Tuple[int, int]:
    """
    Ask /look/<player> once to determine board size.
    """
    url = f"{base_url}/look/{player}"
    resp = requests.get(url, timeout=10)
    resp.raise_for_status()
    (size, err) = parse_board_state(resp.text)
    if err or size is None:
        raise RuntimeError(f"Failed to parse board from /look: {err}")
    rows, cols = size
    # Validate line count matches rows*cols as well:
    ok, msg = validate_board_state(resp.text, rows, cols)
    if not ok:
        raise RuntimeError(f"/look returned invalid state: {msg}")
    return rows, cols


def flip_move(base_url: str, player: str, r: int, c: int, expect_rows: int, expect_cols: int, move_num: int) -> None:
    """
    Perform a flip and log result. Mark mismatches when HTTP/body doesn't meet expectations.
    """
    url = f"{base_url}/flip/{player}/{r},{c}"
    t0 = time.perf_counter()
    try:
        resp = requests.get(url, timeout=10)
        dt = (time.perf_counter() - t0) * 1000.0  # ms
    except Exception as e:
        log_line(f"[{player}] move {move_num:03d} ({r},{c}) NETWORK_ERROR {type(e).__name__}: {e}")
        return

    etag = resp.headers.get("ETag", "").strip()
    status = resp.status_code

    if status == 200:
        ok, msg = validate_board_state(resp.text, expect_rows, expect_cols)
        if ok:
            log_line(f"[{player}] move {move_num:03d} ({r},{c}) 200 OK v={etag} time={dt:.2f}ms")
        else:
            log_line(f"[{player}] move {move_num:03d} ({r},{c}) 200 MISMATCH v={etag} time={dt:.2f}ms :: {msg}")
    elif status == 409:
        # 409 is *expected* for illegal flips; just record the message
        body = (resp.text or "").strip().replace("\n", " ")
        if not body:
            body = "<no message>"
        log_line(f"[{player}] move {move_num:03d} ({r},{c}) 409 FlipError v={etag} time={dt:.2f}ms :: {body}")
    else:
        body = (resp.text or "").strip().replace("\n", " ")
        log_line(f"[{player}] move {move_num:03d} ({r},{c}) UNEXPECTED_STATUS {status} v={etag} time={dt:.2f}ms :: {body}")


def player_worker(base_url: str, player: str, rows: int, cols: int, moves: int) -> None:
    """
    Execute random flip moves with tiny random sleeps.
    """
    rng = random.Random()
    for i in range(1, moves + 1):
        r = rng.randrange(rows)
        c = rng.randrange(cols)
        flip_move(base_url, player, r, c, rows, cols, i)
        # Sleep between 0.1ms and 2ms
        time.sleep(rng.uniform(0.0001, 0.002))
    log_line(f"[{player}] finished {moves} moves.")


def resolve_base_url(argv: list[str]) -> str:
    """
    Accept:
      - simulation.py <port>
      - simulation.py <host> <port>
      - simulation.py <protocol_host_port>
    """
    if len(argv) == 2:
        # given port only
        host = "http://localhost"
        port = argv[1]
        return f"{host}:{int(port)}"
    elif len(argv) == 3:
        host = argv[1]
        port = int(argv[2])
        if not host.startswith("http://") and not host.startswith("https://"):
            host = "http://" + host
        return f"{host}:{port}"
    elif len(argv) == 1:
        # default to localhost:8080
        return "http://localhost:8080"
    else:
        # single string maybe already full URL
        return argv[1]


def main(argv: list[str]) -> None:
    base_url = resolve_base_url(argv)

    # reset log
    with open(LOG_FILE, "w", encoding="utf-8") as f:
        f.write(f"=== Simulation log for {base_url} ===\n")

    # discover board size from /look with a temp player
    try:
        rows, cols = get_board_size(base_url, "probe")
        log_line(f"Discovered board size: {rows}x{cols}")
    except Exception as e:
        log_line(f"FATAL: could not get board size from server: {e}")
        print("Failed to get board size. See simulation_log.txt")
        sys.exit(2)

    players = ["P1", "P2", "P3", "P4"]
    moves_each = 100

    log_line(f"Players: {players}, moves_each={moves_each}, sleep=[0.1ms..2ms]")
    log_line("Starting threads...\n")

    threads = []
    start = time.perf_counter()
    for p in players:
        t = threading.Thread(target=player_worker, args=(base_url, p, rows, cols, moves_each), daemon=True)
        threads.append(t)
        t.start()

    for t in threads:
        t.join()

    elapsed = time.perf_counter() - start
    # final verification via /look
    try:
        resp = requests.get(f"{base_url}/look/summary", timeout=10)
        final_etag = resp.headers.get("ETag", "").strip()
        ok, msg = validate_board_state(resp.text, rows, cols)
        summary = "OK" if ok else f"INVALID({msg})"
    except Exception as e:
        final_etag = "n/a"
        summary = f"LOOK_FAILED({type(e).__name__}: {e})"

    log_line("\n=== Summary ===")
    log_line(f"Elapsed: {elapsed:.4f}s")
    log_line(f"Final ETag/version: {final_etag}")
    log_line(f"Final board validation: {summary}")

    print("Simulation complete. See simulation_log.txt for details.")


if __name__ == "__main__":
    main(sys.argv)
