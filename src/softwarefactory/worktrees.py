"""One task = one git worktree on its own branch. Agents never touch the main checkout, and no session carries over between tasks."""

from __future__ import annotations

import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path


class WorktreeError(RuntimeError):
    pass


class Worktrees:
    def __init__(self, repo: str | Path, root: str | Path, run=subprocess.run):
        self.repo, self.root, self._run = Path(repo), Path(root), run

    def git(self, *args: str, cwd: str | Path | None = None, check: bool = True) -> str:
        p = self._run(["git", *args], cwd=cwd or self.repo, capture_output=True, text=True, check=False)
        if check and p.returncode != 0:
            raise WorktreeError(f"git {args[0]} failed: {(p.stderr or '').strip()[-300:]}")
        return p.stdout

    def path(self, task_id: str) -> Path:
        return self.root / task_id

    def create(self, task_id: str, base: str) -> tuple[Path, str]:
        """A fresh worktree and branch `factory/<id>` cut from `base`. An existing one is refused: sessions are never reused."""
        wt, branch = self.path(task_id), f"factory/{task_id}"
        if wt.exists():
            raise WorktreeError(f"worktree for task {task_id} already exists")
        self.root.mkdir(parents=True, exist_ok=True)
        self.git("worktree", "add", "-b", branch, str(wt), base)
        return wt, branch

    @staticmethod
    def _scrub(wt: Path) -> None:
        """Build output is never part of a change: bytecode and test caches are removed before anything is staged."""
        for d in [*wt.rglob("__pycache__"), *wt.rglob(".pytest_cache")]:
            if ".git" not in d.parts:
                shutil.rmtree(d, ignore_errors=True)

    def diff(self, task_id: str, base: str) -> str:
        """Everything the task changed since `base`, new files included."""
        wt = self.path(task_id)
        self._scrub(wt)
        self.git("add", "-A", cwd=wt)
        return self.git("diff", "--cached", "--no-color", base, cwd=wt)

    def files(self, task_id: str, base: str) -> list[str]:
        wt = self.path(task_id)
        self._scrub(wt)
        self.git("add", "-A", cwd=wt)
        return [f for f in self.git("diff", "--cached", "--name-only", base, cwd=wt).splitlines() if f]

    @contextmanager
    def base_with(self, task_id: str, base: str, tests: list[str]):
        """A throw-away checkout of `base` plus only the task's new test files: where the new tests must FAIL (red-to-green)."""
        tmp = self.root / f"{task_id}-base"
        self.git("worktree", "add", "--detach", str(tmp), base)
        try:
            for t in tests:
                (tmp / t).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy(self.path(task_id) / t, tmp / t)
            yield tmp
        finally:
            self.git("worktree", "remove", "--force", str(tmp), check=False)

    def remove(self, task_id: str) -> None:
        """Drop the worktree directory; the branch stays (the PR needs it)."""
        self.git("worktree", "remove", "--force", str(self.path(task_id)))
