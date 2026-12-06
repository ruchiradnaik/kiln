"""Keep a Cloudflare named tunnel alive next to `factory serve`, so the chat platform's fixed https hostname always reaches this machine.

Optional: with no `FACTORY_TUNNEL_TOKEN` nothing runs and you bring your own proxy. The token (Cloudflare Zero Trust > Tunnels, hostname
-> http://localhost:<port>) goes to cloudflared through its environment, never argv, so it does not show in `ps`.
shortcut: restart on exit with capped backoff, no health probe of the public URL; add one if a connected-but-dead tunnel ever shows up."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import threading
import time

TOKEN_ENV = "FACTORY_TUNNEL_TOKEN"


def argv() -> list[str]:
    return ["cloudflared", "tunnel", "--no-autoupdate", "run"]  # the token comes from TUNNEL_TOKEN


def start(env=None, *, spawn=subprocess.Popen, sleep=time.sleep, log=sys.stderr, max_runs: int | None = None):
    """Supervise cloudflared on a daemon thread. Returns the thread, or None when no token is set. A missing binary is said, not fatal."""
    env = os.environ if env is None else env
    token = env.get(TOKEN_ENV, "").strip()
    if not token:
        return None
    if spawn is subprocess.Popen and not shutil.which("cloudflared"):
        print(
            "factory: FACTORY_TUNNEL_TOKEN is set but cloudflared is not installed (brew install cloudflared)",
            file=log,
            flush=True,
        )
        return None

    def run():
        delay, runs = 2.0, 0
        while max_runs is None or runs < max_runs:
            runs += 1
            began = time.monotonic()
            code = spawn(argv(), env={**env, "TUNNEL_TOKEN": token}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL).wait()
            delay = 2.0 if time.monotonic() - began > 60 else min(delay * 2, 60.0)  # a tunnel that held a minute starts over
            print(f"factory: cloudflared exited ({code}); restarting in {delay:.0f}s", file=log, flush=True)
            sleep(delay)

    t = threading.Thread(target=run, daemon=True, name="tunnel")
    t.start()
    return t
