"""The production server keeps idle connections open longer than Safari does.

uvicorn's default closes an idle keep-alive connection after 5 seconds. A
browser that sends a save on that connection as the server closes it loses
the request on the wire: Rally never sees it, and the page says "Failed to
save item", with no error in the server's logs. Safari does not resend it, but
its engine closes its own idle connections after about 30 seconds, so with a
longer server timeout it closes first and never sends on a dying connection. static/network_retry.js covers the rest (tests/visual).
"""

from __future__ import annotations

import re
import shlex
import socket
import threading
import time
from pathlib import Path

import uvicorn

ENTRYPOINT = Path(__file__).parent.parent / "entrypoint.sh"


def production_keep_alive() -> int:
    """The --timeout-keep-alive the Docker entrypoint starts uvicorn with."""
    line = next(
        line
        for line in ENTRYPOINT.read_text().splitlines()
        if re.match(r"\s*exec uvicorn rally\.main:app", line)
    )
    args = shlex.split(line)
    assert "--timeout-keep-alive" in args, "production would close idle connections at 5 s"
    return int(args[args.index("--timeout-keep-alive") + 1])


def test_production_outlasts_safaris_idle_connection():
    # WebKit closed its idle connections 29 s after last use when measured.
    assert production_keep_alive() >= 75


async def _ok(scope, receive, send):
    if scope["type"] != "http":
        return
    await send({"type": "http.response.start", "status": 200, "headers": []})
    await send({"type": "http.response.body", "body": b"ok"})


def test_a_connection_idle_past_five_seconds_still_carries_a_save():
    """The behaviour itself: a gap past the old timeout, on one socket."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    server = uvicorn.Server(
        uvicorn.Config(
            _ok,
            host="127.0.0.1",
            port=port,
            timeout_keep_alive=production_keep_alive(),
            log_level="warning",
        )
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        deadline = time.monotonic() + 10
        while not server.started:
            assert time.monotonic() < deadline, "server did not start"
            time.sleep(0.05)
        request = b"PUT /api/todos/1 HTTP/1.1\r\nHost: rally\r\nContent-Length: 0\r\n\r\n"
        with socket.create_connection(("127.0.0.1", port), timeout=5) as conn:
            conn.sendall(request)
            assert conn.recv(1024).startswith(b"HTTP/1.1 200")
            time.sleep(5.5)  # past uvicorn's 5-second default
            conn.sendall(request)
            assert conn.recv(1024).startswith(b"HTTP/1.1 200")
    finally:
        server.should_exit = True
        thread.join(timeout=10)
