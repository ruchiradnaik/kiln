"""The worker on a person's machine (slice 2 of the team split). `factory runner` leases this person's jobs from the coordinator and runs
each on a just-in-time GitHub Actions runner (runners.py); inside that runner, `factory work --job <id>` does the job with the local
pipeline, the OrbStack sandbox and the person's own Claude sign-in.

shortcut: `work` runs the job against this machine's task store and claims; moving them onto the coordinator's (task.save, claim, audit
over HTTP) is the next step of slice 2."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from collections.abc import Callable

from . import net
from .actors import Actor
from .triggers import Trigger


class Client:
    def __init__(self, url: str, token: str, post: Callable | None = None):
        self.url, self.token, self._post = url.rstrip("/"), token, post

    def call(self, op: str, body: dict | None = None):
        if self._post:
            return self._post(op, body or {})
        req = urllib.request.Request(f"{self.url}/w/{op}", json.dumps(body or {}).encode(),
                                     {"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})  # fmt: skip
        with net.urlopen(req, timeout=30) as r:  # noqa: S310 - the coordinator URL from the operator's config
            return json.load(r)["result"]


def serve_once(c: Client, start_runner: Callable[[str], int], beat_s: float = 30.0, sleep=time.sleep) -> str:
    """Lease one job, run it on a one-job runner while heartbeating, then complete it. Returns what happened, for the log."""
    job = c.call("lease")
    if not job:
        return "idle"
    stop = threading.Event()

    def beat():
        while not stop.wait(beat_s):
            try:
                c.call("heartbeat", {"job": job["id"]})
            except Exception:  # noqa: BLE001 - a missed beat only risks a takeover, never the job
                pass

    t = threading.Thread(target=beat, daemon=True)
    t.start()
    try:
        rc = start_runner(c.call("runner", {"job": job["id"]}))
    except Exception as exc:  # noqa: BLE001 - say it, fail the job, keep serving
        rc = -1
        print(f"factory runner: job {job['id']}: {type(exc).__name__}: {exc}", flush=True)
    finally:
        stop.set()
    c.call("complete", {"job": job["id"], "ok": rc == 0})
    return f"job {job['id']}: {'done' if rc == 0 else f'failed ({rc})'}"


def trigger_of(job: dict) -> Trigger:
    t = dict(job["trigger"])
    return Trigger(t["source"], t["key"], t["text"], Actor(**t["actor"]), t.get("thread", ""), t.get("repo", ""))


def work(c: Client, job_id: str, pipeline_for) -> int:
    """Inside the runner: do the leased job with this machine's pipeline. 0 when it reached a PR or a person's decision. A hosted run
    completes its own job (no machine loop is waiting on it)."""
    job = c.call("job", {"job": job_id})
    task = pipeline_for(job["trigger"].get("repo", "")).start(trigger_of(job))
    if job.get("data", {}).get("hosted"):
        c.call("complete", {"job": job_id, "ok": task is not None})
    return 0 if task is not None else 1
