"""The one inbound HTTP endpoint, for every chat platform. The platform's `http` callable verifies the request, answers whatever the platform
needs answered at once (a challenge, a 401), and returns the message to work on. We reply immediately and work in the background.

shortcut: one worker, so tasks run one after another (the task store, claims and audit log are not safe for concurrent writers).
Upgrade with locks on those three when parallel tasks matter."""

from __future__ import annotations

import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .chat import Message, Platform

MAX_BODY = 1_000_000


def serve(
    platform: Platform, handle: Callable[[Message], None], port: int | None = None, host: str | None = None
) -> ThreadingHTTPServer:
    """Returns the server; the caller runs `serve_forever`. `server.pool` is the one worker, for periodic jobs too."""
    pool = ThreadPoolExecutor(max_workers=1)

    def work(m: Message) -> None:
        try:
            handle(m)
        except Exception as exc:  # noqa: BLE001 - never kill the worker; the person sees nothing, the operator sees stderr
            print(f"factory: handling a chat message failed: {type(exc).__name__}: {exc}", file=sys.stderr)

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code: int, body: bytes = b"{}") -> None:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802 - http.server's name
            n = int(self.headers.get("Content-Length") or 0)
            if self.path != platform.path or not 0 < n <= MAX_BODY:
                return self._reply(404 if self.path != platform.path else 413)
            try:
                status, body, m = platform.http({k.lower(): v for k, v in self.headers.items()}, self.rfile.read(n))
            except Exception:  # noqa: BLE001 - a request we cannot even read is refused, not a crash
                return self._reply(400)
            if m:
                platform.adapter.record(m)
                pool.submit(work, m)
            self._reply(status, body)

        def log_message(self, *a):  # quiet: the audit log is the record
            pass

    server = ThreadingHTTPServer((host or platform.host, platform.port if port is None else port), Handler)
    server.pool = pool
    return server
