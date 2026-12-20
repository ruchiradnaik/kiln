"""The one inbound HTTP endpoint, for every chat platform. The platform's `http` callable verifies the request, answers whatever the platform
needs answered at once (a challenge, a 401), and returns the message to work on. We reply immediately and work in the background.

shortcut: one worker, so tasks run one after another (the task store, claims and audit log are not safe for concurrent writers).
Upgrade with locks on those three when parallel tasks matter."""

from __future__ import annotations

import sys
import urllib.parse
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from .chat import Message, Platform

MAX_BODY = 1_000_000


class _LoudPool(ThreadPoolExecutor):
    """The one worker. A job that raises is printed to the log: before, it vanished with its future and a task sat in one state."""

    def submit(self, fn, /, *args, **kwargs):
        fut = super().submit(fn, *args, **kwargs)
        fut.add_done_callback(lambda f: f.exception() and print(f"kiln: a job failed: {f.exception()!r}", file=sys.stderr))
        return fut


def serve(
    platform: Platform, handle: Callable[[Message], None], port: int | None = None, host: str | None = None
) -> ThreadingHTTPServer:
    """Returns the server; the caller runs `serve_forever`. `server.pool` is the one worker, for periodic jobs too."""
    pool = _LoudPool(max_workers=1)

    def work(m: Message) -> None:
        try:
            handle(m)
        except Exception as exc:  # noqa: BLE001 - never kill the worker; the person sees nothing, the operator sees stderr
            print(f"kiln: handling a chat message failed: {type(exc).__name__}: {exc}", file=sys.stderr)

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

        def do_GET(self):  # noqa: N802 - only the pages a platform names (an OAuth install, the local chat page); everything else is 404
            path, _, query = self.path.partition("?")
            if path not in platform.get:
                return self._reply(404)
            try:
                status, page, *kind = platform.get[path]({k: v[0] for k, v in urllib.parse.parse_qs(query).items()})
            except Exception as exc:  # noqa: BLE001 - a failed exchange is said on the page, never a crash
                print(f"kiln: {path} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                status, page, kind = 502, b"That did not work. Start again from the kiln setup window.", []
            self.send_response(status)
            self.send_header("Content-Type", kind[0] if kind else "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(page)))
            self.end_headers()
            self.wfile.write(page)

        def log_message(self, *a):  # quiet: the audit log is the record
            pass

    server = ThreadingHTTPServer((host or platform.host, platform.port if port is None else port), Handler)
    server.pool = pool
    return server
