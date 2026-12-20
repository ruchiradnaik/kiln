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

    def sync(self, base: str) -> str:
        """Bring `base` up to date with origin before a task reads or branches from it, only where that loses nothing: a fast-forward,
        and in the main checkout only when it is on `base` with no local changes. Otherwise the task works from `base` as it is and the
        returned note says why. A stale base means fixing what is already fixed (the first live run did)."""
        if "origin" not in self.git("remote", check=False).split():
            return ""  # a local-only repo is as fresh as it gets
        if self._run(
            ["git", "fetch", "-q", "origin", base], cwd=self.repo, capture_output=True, text=True, check=False
        ).returncode:
            return "could not fetch origin"
        on = self.git("rev-parse", "--abbrev-ref", "HEAD", check=False).strip()
        if on != base:  # not checked out here: git updates the branch itself, and refuses anything but a fast-forward
            p = self._run(
                ["git", "fetch", "-q", "origin", f"{base}:{base}"], cwd=self.repo, capture_output=True, text=True, check=False
            )
            return "" if p.returncode == 0 else f"{base} has diverged from origin"
        if self.git("status", "--porcelain", "--untracked-files=no").strip():
            return "the main checkout has local changes"
        p = self._run(
            ["git", "merge", "-q", "--ff-only", f"origin/{base}"], cwd=self.repo, capture_output=True, text=True, check=False
        )
        return "" if p.returncode == 0 else f"{base} has diverged from origin"

    def create(self, task_id: str, base: str) -> tuple[Path, str]:
        """A fresh worktree and branch `factory/<id>` cut from `base`. An existing one is refused: sessions are never reused."""
        wt, branch = self.path(task_id), f"kiln/{task_id}"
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

    def remove_if_safe(self, task_id: str) -> str:
        """Drop a finished task's worktree; the branch stays (the PR needs it). Returns "" when it is gone, else why it is kept: never
        with uncommitted changes, never with commits that are on no remote (rule 11). No --force: git refuses anything else."""
        wt = self.path(task_id)
        if not wt.is_dir():
            return ""
        if self.git("status", "--porcelain", cwd=wt, check=False).strip():
            return "uncommitted changes"
        if not self.git("branch", "-r", "--contains", "HEAD", cwd=wt, check=False).strip():
            return "commits that are on no remote"
        try:
            self.git("worktree", "remove", str(wt))
        except WorktreeError as exc:
            return str(exc)
        return ""
