# server.py
from __future__ import annotations
import sys
from typing import Optional
from flask import Flask, Response, request, send_from_directory
from board import Board, FlipError
import commands

app = Flask(__name__, static_folder=".")

BOARD: Optional[Board] = None

# ----------------- serve frontend -----------------
@app.route("/", methods=["GET"])
def index():
    # Your existing index.html stays unchanged.
    return send_from_directory("..", "public/index.html")

# ----------------- API -----------------

def _etag(version: int) -> str:
    return f'"{version}"'

@app.route("/look/<player>", methods=["GET"])
def http_look(player: str):
    assert BOARD is not None
    state, version = commands.look(BOARD, player)

    # optional If-None-Match support (304)
    inm = request.headers.get("If-None-Match")
    if inm:
        try:
            cli_v = int(inm.strip('"'))
            if cli_v >= version:
                return Response(status=304, headers={"ETag": _etag(version)})
        except ValueError:
            pass

    return Response(state, mimetype="text/plain; charset=utf-8", headers={"ETag": _etag(version)})

@app.route("/flip/<player>/<rc>", methods=["GET"])
def http_flip(player: str, rc: str):
    assert BOARD is not None
    try:
        r_s, c_s = rc.split(",")
        r, c = int(r_s), int(c_s)
    except Exception:
        return Response("bad coordinates", status=409, mimetype="text/plain; charset=utf-8")

    try:
        state, version = commands.flip(BOARD, player, r, c)
        return Response(state, mimetype="text/plain; charset=utf-8", headers={"ETag": _etag(version)})
    except FlipError as e:
        return Response(str(e), status=409, mimetype="text/plain; charset=utf-8")

@app.route("/replace/<player>/<src>/<dst>", methods=["GET"])
def http_replace(player: str, src: str, dst: str):
    assert BOARD is not None
    state, version = commands.map(BOARD, player, src, dst)
    return Response(state, mimetype="text/plain; charset=utf-8", headers={"ETag": _etag(version)})

@app.route("/watch/<player>", methods=["GET"])
def http_watch(player: str):
    """
    - If the client calls /watch with NO `since`: we block until *next* change, then 200 + body.
      (Maintains compatibility with your current frontend — no spamming.)
    - If the client passes ?since=<int> (or If-None-Match):
        * If newer exists → 200 + body immediately
        * Else wait up to ?timeout=<ms> (default 25000), then:
            - 200 + body if changed, else 304 Not Modified
    """
    assert BOARD is not None

    # parse since from query or If-None-Match
    since_param = request.args.get("since")
    inm = request.headers.get("If-None-Match")

    since: Optional[int]
    if since_param is not None:
        try:
            since = int(since_param)
        except ValueError:
            since = None
    elif inm:
        try:
            since = int(inm.strip('"'))
        except ValueError:
            since = None
    else:
        since = None  # compatibility mode: block until change

    # timeout
    timeout_ms = request.args.get("timeout")
    if timeout_ms is None:
        timeout_sec: Optional[float] = 25.0 if since is not None else None
    else:
        try:
            timeout_sec = max(0, int(timeout_ms)) / 1000.0
        except ValueError:
            timeout_sec = 25.0

    changed, state, version = commands.watch(BOARD, player, since, timeout_sec)

    if not changed and since is not None:
        # conditional wait timed out with no change
        return Response(status=304, headers={"ETag": _etag(version)})

    # changed (or unconditional blocking mode): return full board
    return Response(state, mimetype="text/plain; charset=utf-8", headers={"ETag": _etag(version)})

# ----------------- main -----------------

def main():
    if len(sys.argv) < 3:
        print("Usage: python server.py <port> <boardfile>", file=sys.stderr)
        sys.exit(2)

    port = int(sys.argv[1])
    boardfile = sys.argv[2]

    global BOARD
    BOARD = Board.parse_from_file(boardfile)

    print(f"Server: http://localhost:{port}")
    print(f"Board:  {boardfile}")

    # threaded=True so /watch can block while other requests proceed (Windows-friendly)
    app.run(host="0.0.0.0", port=port, threaded=True)

if __name__ == "__main__":
    main()
