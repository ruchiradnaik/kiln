"""Allowlist egress proxy for the Claude Code sandbox containers. Standard library only: it is copied into the sandbox image.

The sandbox containers sit on an internal container network with no route out; this proxy is the only thing they can reach, and it
is also attached to a network with egress. It forwards exactly the `host:port` pairs in `--allow` and refuses everything else.
Every refused request is logged (UTC time, step, method, target) so a legitimate endpoint that was missed shows up in the log.

    python egress_proxy.py --listen 0.0.0.0:3128 --allow api.anthropic.com:443 --step implement --log /log/blocked.log

* HTTPS: `CONNECT host:443` is tunnelled if `host:443` is allowed. Nothing inside the tunnel is looked at.
* Plain HTTP: `GET http://host:8100/...` is forwarded (one request per connection) if `host:8100` is allowed.
"""

from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timezone
from urllib.parse import urlsplit

MAX_HEAD = 65536


def parse_target(method: str, target: str) -> tuple[str, int] | None:
    """(host, port) a request line asks for, or None if it is malformed."""
    try:
        if method == "CONNECT":
            host, _, port = target.rpartition(":")
            return (host.strip("[]").lower(), int(port)) if host else None
        u = urlsplit(target)
        if u.scheme != "http" or not u.hostname:
            return None
        return u.hostname.lower(), u.port or 80
    except ValueError:
        return None


class Proxy:
    def __init__(self, allow: set[str], step: str = "", log=None):
        self.allow = {a.lower() for a in allow}
        self.step = step
        self.log = log or (lambda line: print(line, file=sys.stderr, flush=True))

    def allowed(self, host: str, port: int) -> bool:
        return f"{host}:{port}" in self.allow

    def blocked(self, method: str, target: str) -> None:
        ts = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        self.log(f"{ts} BLOCKED step={self.step or '-'} {method} {target[:200]}")

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), timeout=30)
            if len(head) > MAX_HEAD:
                raise ValueError
            line, _, rest = head.partition(b"\r\n")
            parts = line.decode("latin-1").split(" ")
            if len(parts) != 3:
                raise ValueError
            method, target, version = parts
            dest = parse_target(method, target)
            if dest is None or not self.allowed(*dest):
                self.blocked(method, target)
                writer.write(b"HTTP/1.1 403 Forbidden\r\nConnection: close\r\nContent-Length: 0\r\n\r\n")
                await writer.drain()
                return
            up_r, up_w = await asyncio.wait_for(asyncio.open_connection(*dest), timeout=15)
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
            else:
                u = urlsplit(target)
                path = (u.path or "/") + (f"?{u.query}" if u.query else "")
                headers = b"\r\n".join(
                    h for h in rest.split(b"\r\n") if h and not h.lower().startswith((b"proxy-", b"connection:"))
                )
                up_w.write(f"{method} {path} {version}\r\n".encode("latin-1") + headers + b"\r\nConnection: close\r\n\r\n")
            await asyncio.gather(_pipe(reader, up_w), _pipe(up_r, writer))
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, ValueError, OSError):
            pass
        finally:
            writer.close()


async def _pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
    try:
        while data := await src.read(65536):
            dst.write(data)
            await dst.drain()
    except OSError:
        pass
    finally:
        try:
            dst.close()
        except OSError:
            pass


async def serve(host: str, port: int, proxy: Proxy) -> None:
    server = await asyncio.start_server(proxy.handle, host, port)
    async with server:
        await server.serve_forever()


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--listen", default="0.0.0.0:3128")
    p.add_argument("--allow", action="append", default=[], help="host:port; repeat for several")
    p.add_argument("--step", default="")
    p.add_argument("--log", help="append refused requests here (also printed on stderr)")
    a = p.parse_args(argv)
    if not a.allow:
        print("refusing to start with an empty allowlist", file=sys.stderr)
        return 2
    logf = open(a.log, "a", buffering=1) if a.log else None

    def log(line: str) -> None:
        print(line, file=sys.stderr, flush=True)
        if logf:
            logf.write(line + "\n")

    host, _, port = a.listen.rpartition(":")
    asyncio.run(serve(host or "0.0.0.0", int(port), Proxy(set(a.allow), a.step, log)))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
