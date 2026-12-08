"""File-level claims: one task, one set of paths. A second task that wants a path another open task holds is refused, so two agents
never edit the same files (the old pipeline's claim label, one level finer)."""

from __future__ import annotations

import json
import os
from fnmatch import fnmatch
from pathlib import Path


class ClaimConflict(RuntimeError):
    def __init__(self, other: str, path: str):
        super().__init__(f"{path} is claimed by task {other}")
        self.other, self.path = other, path


def _overlap(a: str, b: str) -> bool:
    a, b = a.rstrip("/"), b.rstrip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/") or fnmatch(a, b) or fnmatch(b, a)


def lock_exclusive(fd: int) -> None:
    """Block until this process holds the lock file. flock on macOS and Linux; on Windows, msvcrt locks its first byte (it retries for
    about ten seconds a call, so it is called until it succeeds). Closing the file releases the lock on both."""
    try:
        import fcntl
    except ImportError:  # Windows
        import msvcrt

        while True:
            try:
                msvcrt.locking(fd, msvcrt.LK_LOCK, 1)
                return
            except OSError:
                continue
    fcntl.flock(fd, fcntl.LOCK_EX)


class ClaimTable:
    def __init__(self, path: str | Path):
        self.path = Path(path)

    def _locked(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(self.path.with_suffix(".lock"), os.O_CREAT | os.O_RDWR, 0o600)
        lock_exclusive(fd)
        return fd

    def _read(self) -> dict[str, list[str]]:
        try:
            return json.loads(self.path.read_text())
        except FileNotFoundError:
            return {}

    def claim(self, task_id: str, paths: list[str]) -> None:
        """All or nothing: either every path is taken for this task, or nothing is and ClaimConflict says which."""
        fd = self._locked()
        try:
            table = self._read()
            for other, held in table.items():
                if other != task_id:
                    for want in paths:
                        for have in held:
                            if _overlap(want, have):
                                raise ClaimConflict(other, want)
            table[task_id] = sorted({*table.get(task_id, []), *paths})
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps(table))
            os.replace(tmp, self.path)
        finally:
            os.close(fd)

    def release(self, task_id: str) -> None:
        fd = self._locked()
        try:
            table = self._read()
            if table.pop(task_id, None) is not None:
                self.path.write_text(json.dumps(table))
        finally:
            os.close(fd)

    def held(self) -> dict[str, list[str]]:
        return self._read()
