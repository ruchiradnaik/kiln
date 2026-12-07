"""The coordinator: the shared state of a team install, served over HTTPS to the workers on each developer's machine. It owns the task store,
the file claims, the audit chain and the job queue, and it is the only thing that posts to chat for a worker. A worker holds one token that
names its person; with it, it can only touch the job it has leased:

    lease -> (task.save / claim / audit / say, while it works) -> complete

State is in SQL (db.py): Postgres on the hosted hub, SQLite for tests and single-machine installs, so several workers, on several
machines, run at once (PLAN_MULTIPLAYER.md M1). A piece of shared work can name a `pool` of twins: when its worker goes silent, another
twin in the pool takes it over (M-Q7)."""

from __future__ import annotations

import hmac
import json
import sys
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .actors import Actor
from .claims import ClaimConflict
from .db import Db, SqlAudit, SqlClaims, SqlTasks
from .tasks import Task
from .triggers import Trigger

LEASE_S = 120  # a worker that stops heartbeating loses its job to the queue
KINDS = ("start", "piece")  # start: a whole task; piece: one twin's part of a shared feature (M2)


class Refused(PermissionError):
    pass


class Coordinator:
    def __init__(
        self,
        state_dir: str | Path,
        tokens: dict[str, str],
        post: Callable[[str, str, str], None],
        clock=time.time,
        db_url: str = "",
        parallel: int = 1,
        hub=None,
    ):
        """`tokens`: secret token -> the person (login) whose worker holds it. `parallel`: jobs one person's worker may hold at once."""
        self.root, self.tokens, self._post, self._clock, self.parallel = Path(state_dir), tokens, post, clock, max(1, parallel)
        self.hub = hub  # runners.Hub: mints the just-in-time runner a leased job runs on (None: workers run jobs directly)
        self.db = Db(db_url or f"sqlite:///{self.root / 'coordinator.db'}")
        self.audit = SqlAudit(self.db, clock)
        self.store = SqlTasks(self.db, self.audit, clock)
        self._lock = threading.RLock()

    # ---- who is calling
    def who(self, token: str) -> str:
        for t, login in self.tokens.items():
            if hmac.compare_digest(t, token):
                return login
        raise Refused("unknown worker token")

    # ---- the job queue (one SQL transaction per change: two coordinators or two workers never hand out the same job)
    @staticmethod
    def _jobs(c) -> list[dict]:
        return [json.loads(r[0]) for r in c.execute("SELECT body FROM jobs ORDER BY seq").fetchall()]  # arrival order

    @staticmethod
    def _put(c, job: dict) -> None:
        c.execute("UPDATE jobs SET body = ? WHERE id = ?", (json.dumps(job), job["id"]))

    def enqueue(self, assignee: str, kind: str, trigger: Trigger, pool: list[str] | None = None, data: dict | None = None) -> str:
        """Called on the coordinator: this person's worker should do this. `pool`: who may take it over if that worker goes silent."""
        if kind not in KINDS:
            raise ValueError(f"unknown job kind {kind}")
        with self._lock, self.db.tx() as c:
            seq = self.db.next(c, "jobs")
            job = {"seq": seq, "id": uuid.uuid4().hex[:10], "assignee": assignee, "kind": kind, "state": "queued", "created": self._clock(),
                   "lease_until": 0.0, "pool": sorted({assignee, *(pool or [])}), "data": data or {},
                   "trigger": {**asdict(trigger), "actor": asdict(trigger.actor)}}  # fmt: skip
            c.execute("INSERT INTO jobs (id, seq, body) VALUES (?, ?, ?)", (job["id"], seq, json.dumps(job)))
            return job["id"]

    def lease(self, login: str) -> dict | None:
        """The oldest job for this person that is queued, or whose worker stopped heartbeating; or a silent twin's piece from a pool this
        person is in (a takeover, audited). At most `parallel` live leases per person."""
        took = None
        with self._lock, self.db.tx() as c:
            now, jobs = self._clock(), self._jobs(c)
            self._seen(c, login)
            if sum(j["assignee"] == login and j["state"] == "leased" and j["lease_until"] > now for j in jobs) >= self.parallel:
                return None
            for j in jobs:
                mine = j["assignee"] == login and j["state"] == "queued"
                stale = j["state"] == "leased" and j["lease_until"] <= now and login in j.get("pool", [j["assignee"]])
                if mine or stale:
                    if j["assignee"] != login:
                        took = (j["id"], j["assignee"])
                        j["assignee"] = login
                    j["state"], j["lease_until"] = "leased", now + LEASE_S
                    self._put(c, j)
                    break
            else:
                return None
        if took:
            self.audit.append("job.takeover", j["trigger"]["key"], Actor("twin", login), job=took[0], frm=took[1])
        return j

    def _leased(self, c, login: str, job_id: str) -> dict:
        row = c.execute("SELECT body FROM jobs WHERE id = ?", (job_id,)).fetchone()
        if not row:
            raise Refused("no such job")
        j = json.loads(row[0])
        if j["assignee"] != login or j["state"] != "leased" or j["lease_until"] <= self._clock():
            raise Refused("that job is not leased to you")
        return j

    def job(self, login: str, job_id: str) -> dict:
        with self._lock, self.db.tx() as c:
            return self._leased(c, login, job_id)

    def _seen(self, c, login: str) -> None:
        now = int(self._clock())
        if c.execute("SELECT 1 FROM counters WHERE name = ?", (f"seen:{login}",)).fetchone():
            c.execute("UPDATE counters SET value = ? WHERE name = ?", (now, f"seen:{login}"))
        else:
            c.execute("INSERT INTO counters (name, value) VALUES (?, ?)", (f"seen:{login}", now))

    def fallback(self, offline_s: int = 900) -> list[str]:
        """Incidents whose owner's machine has not asked for work in `offline_s`, sent to a GitHub-hosted runner with that owner's own
        stored token (OQ1). Anything else waits for a machine. Returns what was dispatched or why not."""
        if self.hub is None:
            return []
        out, now = [], self._clock()
        with self._lock, self.db.tx() as c:
            due = []
            for j in self._jobs(c):
                row = c.execute("SELECT value FROM counters WHERE name = ?", (f"seen:{j['assignee']}",)).fetchone()
                quiet = now - (row[0] if row else 0) >= offline_s
                tried = j.get("data", {}).get(
                    "no_hosted"
                )  # its owner stored no token: it waits for a machine, without asking again
                if (
                    j["state"] == "queued"
                    and j["trigger"]["source"] == "incident"
                    and not tried
                    and now - j["created"] >= offline_s
                    and quiet
                ):
                    j["state"], j["lease_until"], j["data"] = "leased", now + 6 * 3600, {**j.get("data", {}), "hosted": True}
                    self._put(c, j)
                    due.append(j)
        for j in due:
            try:
                self.hub.hosted(j["assignee"], j["id"])
                self.audit.append(
                    "runner.hosted", j["trigger"]["key"], Actor("bot", "factory"), job=j["id"], person=j["assignee"]
                )
                out.append(f"{j['id']}: hosted run for {j['assignee']}")
            except Exception as exc:  # noqa: BLE001 - no stored token (or GitHub refused): back to the queue for a machine
                with self._lock, self.db.tx() as c:
                    j["state"], j["lease_until"], j["data"] = (
                        "queued",
                        0.0,
                        {**j["data"], "hosted": False, "no_hosted": str(exc)[:200]},
                    )
                    self._put(c, j)
                out.append(f"{j['id']}: waits for a machine ({type(exc).__name__})")
        return out

    def runner(self, login: str, job_id: str) -> str:
        """A one-job runner on this person's machine for the job they hold, and the worker workflow dispatched to it."""
        self.job(login, job_id)
        if self.hub is None:
            raise Refused("this coordinator has no GitHub runner hub configured")
        out = self.hub.jit(login, job_id)
        self.audit.append("runner.jit", job_id, Actor("bot", "factory"), person=login)
        return out

    def heartbeat(self, login: str, job_id: str) -> None:
        with self._lock, self.db.tx() as c:
            j = self._leased(c, login, job_id)
            j["lease_until"] = self._clock() + LEASE_S
            self._put(c, j)

    def complete(self, login: str, job_id: str, ok: bool = True) -> None:
        with self._lock, self.db.tx() as c:
            j = self._leased(c, login, job_id)
            j["state"] = "done" if ok else "failed"
            self._put(c, j)

    # ---- state a worker may touch, only while it holds the job
    def save_task(self, login: str, job_id: str, task: dict) -> None:
        with self._lock:
            j = self.job(login, job_id)
            key = j["trigger"]["key"]
            tk = (task.get("trigger") or {}).get("key", "")
            if not (tk == key or tk.startswith(key + "#")):
                raise Refused("that task is not this job's")
            task = {**task, "state": task.get("state", "decided")}
            from .tasks import State

            t = Task(**{**task, "state": State(task["state"])})
            try:
                if self.store.get(t.id).trigger["key"] != tk:
                    raise Refused("task id belongs to another request")
            except FileNotFoundError:
                pass
            self.store.save(t)

    def get_task(self, task_id: str) -> dict:
        t = self.store.get(task_id)
        return {**asdict(t), "state": t.state.value}

    def all_tasks(self) -> list[dict]:
        return [{**asdict(t), "state": t.state.value} for t in self.store.all()]

    def _claims(self, repo: str) -> SqlClaims:
        return SqlClaims(self.db, repo or "default")

    def claim(self, login: str, job_id: str, repo: str, task_id: str, paths: list[str]) -> dict:
        with self._lock:
            self.job(login, job_id)
            try:
                self._claims(repo).claim(task_id, paths)
            except ClaimConflict as c:
                return {"ok": False, "other": c.other, "path": c.path}
            return {"ok": True}

    def release(self, login: str, job_id: str, repo: str, task_id: str) -> None:
        with self._lock:
            self.job(login, job_id)
            self._claims(repo).release(task_id)

    def held(self, repo: str) -> dict:
        return self._claims(repo).held()

    def audit_append(self, login: str, job_id: str, event: str, task_id: str, actor: dict, cost_usd: float, data: dict) -> dict:
        with self._lock:
            self.job(login, job_id)
            if actor.get("kind") == "human" and actor.get("id") != login:
                raise Refused("a worker can only record its own person as the human actor")
            return self.audit.append(event, task_id, Actor(actor["kind"], actor["id"]), cost_usd=cost_usd, **data)

    def say(self, login: str, job_id: str, text: str) -> None:
        """Only into the thread the job came from: a worker cannot post anywhere else."""
        with self._lock:
            j = self.job(login, job_id)
            channel, _, thread = j["trigger"]["thread"].partition("/")
        self._post(channel, thread, text)


def serve(co: Coordinator, port: int = 8081, host: str = "127.0.0.1", wf=None) -> ThreadingHTTPServer:
    """`wf`: the multiplayer Workforce (workforce.py), whose piece operations are served next to the job queue."""
    ops: dict[str, Callable[[str, dict], object]] = {
        "lease": lambda who, b: co.lease(who),
        "job": lambda who, b: co.job(who, b["job"]),
        "runner": lambda who, b: co.runner(who, b["job"]),
        "heartbeat": lambda who, b: co.heartbeat(who, b["job"]),
        "complete": lambda who, b: co.complete(who, b["job"], bool(b.get("ok", True))),
        "task.save": lambda who, b: co.save_task(who, b["job"], b["task"]),
        "task.get": lambda who, b: co.get_task(b["id"]),
        "task.all": lambda who, b: co.all_tasks(),
        "claim": lambda who, b: co.claim(who, b["job"], b["repo"], b["task"], b["paths"]),
        "release": lambda who, b: co.release(who, b["job"], b["repo"], b["task"]),
        "held": lambda who, b: co.held(b["repo"]),
        "audit": lambda who, b: co.audit_append(who, b["job"], b["event"], b["task"], b["actor"], float(b.get("cost", 0)), b.get("data", {})),
        "say": lambda who, b: co.say(who, b["job"], str(b["text"])[:3500]),
    }  # fmt: skip
    if wf is not None:
        ops |= {
            "piece.checkpoint": lambda who, b: wf.checkpoint(who, b["job"], str(b["ref"])),
            "piece.inbox": lambda who, b: wf.inbox(who, b["job"]),
            "piece.change": lambda who, b: wf.request_change(who, b["job"], int(b["piece"]), str(b["text"])),
            "piece.lease": lambda who, b: wf.lease_shared(who, b["job"], str(b["path"])),
            "piece.done": lambda who, b: wf.done(who, b["job"]),
            "migration": lambda who, b: wf.migration_number(str(b["repo"])),
        }  # fmt: skip

    class H(BaseHTTPRequestHandler):
        def _reply(self, code: int, body) -> None:
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_POST(self):  # noqa: N802
            op = self.path.removeprefix("/w/")
            try:
                who = co.who(self.headers.get("Authorization", "").removeprefix("Bearer "))
            except Refused:
                return self._reply(401, {"error": "unknown worker token"})
            if op not in ops:
                return self._reply(404, {"error": "no such operation"})
            n = min(int(self.headers.get("Content-Length") or 0), 2_000_000)
            try:
                self._reply(200, {"result": ops[op](who, json.loads(self.rfile.read(n) or b"{}"))})
            except Refused as exc:
                self._reply(403, {"error": str(exc)})
            except (KeyError, TypeError, ValueError, FileNotFoundError) as exc:
                self._reply(400, {"error": f"{type(exc).__name__}: {exc}"})
            except Exception as exc:  # noqa: BLE001 - a bad call must not kill the coordinator
                print(f"coordinator: {op} failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                self._reply(500, {"error": "failed"})

        def log_message(self, *a):
            pass

    return ThreadingHTTPServer((host, port), H)
