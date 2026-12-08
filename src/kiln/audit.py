"""The audit log: every agent action, who triggered it, what it cost. Append-only JSON lines, hash-chained so an edit or a deleted
line is detectable (`verify`). It is local: only metadata ever leaves the machine (SAFETY.md rule 10)."""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path

from .actors import Actor

SECRET = re.compile(r"(ghp_|gho_|ghs_|github_pat_|sk-ant-|xox[bap]-|AKIA)[A-Za-z0-9_\-]{8,}|-----BEGIN [A-Z ]*PRIVATE KEY-----")
GENESIS = "0" * 64


def redact(value):
    """A token that slipped into an event is replaced before it is written."""
    if isinstance(value, str):
        return SECRET.sub("[redacted]", value)
    if isinstance(value, dict):
        return {k: redact(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [redact(v) for v in value]
    return value


def _digest(prev: str, body: dict) -> str:
    return hashlib.sha256((prev + json.dumps(body, sort_keys=True, separators=(",", ":"))).encode()).hexdigest()


class AuditLog:
    def __init__(self, path: str | Path, clock=time.time):
        self.path, self._clock = Path(path), clock

    def read(self) -> list[dict]:
        try:
            return [json.loads(line) for line in self.path.read_text().splitlines() if line.strip()]
        except FileNotFoundError:
            return []

    def append(self, event: str, task_id: str, actor: Actor, *, cost_usd: float = 0.0, **data) -> dict:
        rows = self.read()
        body = {
            "seq": len(rows) + 1,
            "ts": self._clock(),
            "event": event,
            "task": task_id,
            "actor": {"kind": actor.kind, "id": actor.id},
            "cost_usd": round(cost_usd, 6),
            "data": redact(data),
        }
        row = {**body, "prev": rows[-1]["hash"] if rows else GENESIS}
        row["hash"] = _digest(row["prev"], body)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        try:
            os.write(fd, (json.dumps(row, sort_keys=True) + "\n").encode())
            os.fsync(fd)
        finally:
            os.close(fd)
        return row

    def verify(self) -> tuple[bool, str]:
        prev = GENESIS
        for i, row in enumerate(self.read(), 1):
            body = {k: row[k] for k in ("seq", "ts", "event", "task", "actor", "cost_usd", "data")}
            if row.get("prev") != prev or row.get("seq") != i or row.get("hash") != _digest(prev, body):
                return False, f"line {i} does not match its chain"
            prev = row["hash"]
        return True, "ok"
