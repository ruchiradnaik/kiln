"""The coordinator's shared state in SQL (PLAN_MULTIPLAYER.md M1, M-Q2): jobs, file claims, tasks and the audit chain. Postgres on the
hosted hub, where many machines write at once; SQLite (the standard library) for tests and single-machine installs. One write is one
transaction holding the database's write lock (`BEGIN IMMEDIATE` on SQLite, `LOCK TABLE ... EXCLUSIVE` on Postgres), so a claim check and
its insert, or an audit row and the hash it chains from, can never interleave with another worker's.

`url`: `sqlite:///path/to/file.db` or `postgresql://...` (needs `pip install psycopg`; the factory itself stays stdlib only)."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from dataclasses import asdict
from pathlib import Path

from .actors import Actor
from .audit import GENESIS, _digest, redact
from .claims import ClaimConflict, _overlap
from .tasks import State, Task, TaskStore

SCHEMA = (
    "CREATE TABLE IF NOT EXISTS jobs (id TEXT PRIMARY KEY, seq INTEGER, body TEXT)",
    "CREATE TABLE IF NOT EXISTS claims (repo TEXT, task TEXT, path TEXT)",
    "CREATE TABLE IF NOT EXISTS tasks (id TEXT PRIMARY KEY, created REAL, body TEXT)",
    "CREATE TABLE IF NOT EXISTS audit (seq INTEGER PRIMARY KEY, body TEXT)",
    "CREATE TABLE IF NOT EXISTS counters (name TEXT PRIMARY KEY, value INTEGER)",
    "CREATE TABLE IF NOT EXISTS features (id TEXT PRIMARY KEY, body TEXT)",
    "CREATE TABLE IF NOT EXISTS messages (seq INTEGER PRIMARY KEY, feature TEXT, recipient TEXT, body TEXT, seen INTEGER)",
    "CREATE TABLE IF NOT EXISTS versions (feature TEXT, path TEXT, seq INTEGER, hash TEXT)",
)


class Db:
    def __init__(self, url: str):
        self.url, self._local = url, threading.local()
        self.pg = url.startswith(("postgres://", "postgresql://"))
        with self.tx() as c:
            for s in SCHEMA:
                c.execute(s)

    def _conn(self):
        conn = getattr(self._local, "conn", None)
        if conn is None:
            if self.pg:
                import psycopg  # noqa: PLC0415 - optional, only on the hub

                conn = psycopg.connect(self.url, autocommit=True)
            else:
                path = self.url.removeprefix("sqlite:///")
                Path(path).parent.mkdir(parents=True, exist_ok=True)
                conn = sqlite3.connect(path, isolation_level=None, timeout=30)
            self._local.conn = conn
        return conn

    @contextmanager
    def tx(self):
        """One write transaction with the database's write lock; `?` placeholders on both engines."""
        conn = self._conn()
        cur = conn.cursor()
        q = (lambda s: s.replace("?", "%s")) if self.pg else (lambda s: s)

        class C:
            def execute(self, sql, args=()):
                cur.execute(q(sql), args)
                return cur

        cur.execute("BEGIN" if self.pg else "BEGIN IMMEDIATE")
        try:
            if self.pg:
                cur.execute("LOCK TABLE jobs, claims, tasks, audit, counters, features, messages, versions IN EXCLUSIVE MODE")
            yield C()
            cur.execute("COMMIT")
        except BaseException:
            cur.execute("ROLLBACK")
            raise

    def next(self, c, name: str) -> int:
        """A number from a named counter, inside the caller's transaction (job order, migration numbers)."""
        row = c.execute("SELECT value FROM counters WHERE name = ?", (name,)).fetchone()
        n = (row[0] if row else 0) + 1
        if row:
            c.execute("UPDATE counters SET value = ? WHERE name = ?", (n, name))
        else:
            c.execute("INSERT INTO counters (name, value) VALUES (?, ?)", (name, n))
        return n


class SqlClaims:
    """ClaimTable's contract (all or nothing, ClaimConflict names the holder) for one repo, in SQL."""

    def __init__(self, db: Db, repo: str):
        self.db, self.repo = db, repo

    def claim(self, task_id: str, paths: list[str]) -> None:
        with self.db.tx() as c:
            rows = c.execute("SELECT task, path FROM claims WHERE repo = ? AND task <> ?", (self.repo, task_id)).fetchall()
            for other, have in rows:
                for want in paths:
                    if _overlap(want, have):
                        raise ClaimConflict(other, want)
            held = {
                r[0] for r in c.execute("SELECT path FROM claims WHERE repo = ? AND task = ?", (self.repo, task_id)).fetchall()
            }
            for p in sorted(set(paths) - held):
                c.execute("INSERT INTO claims (repo, task, path) VALUES (?, ?, ?)", (self.repo, task_id, p))

    def release(self, task_id: str) -> None:
        with self.db.tx() as c:
            c.execute("DELETE FROM claims WHERE repo = ? AND task = ?", (self.repo, task_id))

    def held(self) -> dict[str, list[str]]:
        with self.db.tx() as c:
            rows = c.execute("SELECT task, path FROM claims WHERE repo = ? ORDER BY path", (self.repo,)).fetchall()
        out: dict[str, list[str]] = {}
        for t, p in rows:
            out.setdefault(t, []).append(p)
        return out


class SqlAudit:
    """AuditLog's contract (append, read, verify; the same hash chain) in one ordered table: many writers, one chain."""

    def __init__(self, db: Db, clock):
        self.db, self._clock = db, clock

    def read(self) -> list[dict]:
        with self.db.tx() as c:
            return [json.loads(r[0]) for r in c.execute("SELECT body FROM audit ORDER BY seq").fetchall()]

    def append(self, event: str, task_id: str, actor: Actor, *, cost_usd: float = 0.0, **data) -> dict:
        with self.db.tx() as c:
            last = c.execute("SELECT seq, body FROM audit ORDER BY seq DESC LIMIT 1").fetchone()
            seq, prev = (last[0] + 1, json.loads(last[1])["hash"]) if last else (1, GENESIS)
            body = {"seq": seq, "ts": self._clock(), "event": event, "task": task_id, "actor": {"kind": actor.kind, "id": actor.id},
                    "cost_usd": round(cost_usd, 6), "data": redact(data)}  # fmt: skip
            row = {**body, "prev": prev, "hash": _digest(prev, body)}
            c.execute("INSERT INTO audit (seq, body) VALUES (?, ?)", (seq, json.dumps(row, sort_keys=True)))
        return row

    def verify(self) -> tuple[bool, str]:
        prev = GENESIS
        for i, row in enumerate(self.read(), 1):
            body = {k: row[k] for k in ("seq", "ts", "event", "task", "actor", "cost_usd", "data")}
            if row.get("prev") != prev or row.get("seq") != i or row.get("hash") != _digest(prev, body):
                return False, f"row {i} does not match its chain"
            prev = row["hash"]
        return True, "ok"


class SqlTasks(TaskStore):
    """TaskStore with its rows in SQL; create, transition and escalate are inherited unchanged."""

    def __init__(self, db: Db, audit, clock):
        self.db, self.audit, self._clock = db, audit, clock

    def save(self, t: Task) -> None:
        t.updated = self._clock()
        body = json.dumps({**asdict(t), "state": t.state.value})
        with self.db.tx() as c:
            if c.execute("SELECT 1 FROM tasks WHERE id = ?", (t.id,)).fetchone():
                c.execute("UPDATE tasks SET body = ? WHERE id = ?", (body, t.id))
            else:
                c.execute("INSERT INTO tasks (id, created, body) VALUES (?, ?, ?)", (t.id, t.created, body))

    def get(self, task_id: str) -> Task:
        with self.db.tx() as c:
            row = c.execute("SELECT body FROM tasks WHERE id = ?", (task_id,)).fetchone()
        if not row:
            raise FileNotFoundError(task_id)  # the file store's error, so callers need no second case
        d = json.loads(row[0])
        return Task(**{**d, "state": State(d["state"])})

    def all(self) -> list[Task]:
        with self.db.tx() as c:
            rows = c.execute("SELECT body FROM tasks ORDER BY created").fetchall()
        return [Task(**{**d, "state": State(d["state"])}) for d in (json.loads(r[0]) for r in rows)]
