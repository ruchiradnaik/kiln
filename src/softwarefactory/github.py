"""GitHub, through the `gh` CLI on the machine the factory runs on (its login, never the sandbox's): open the draft PR, then watch it. The
watcher turns what happens on GitHub into task events: CI passed or failed, a person pushed to the branch, a person merged or closed.
Nothing here can merge: it only reads who did."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable

from .actors import FACTORY, from_login
from .tasks import State, Task, TaskStore

Run = Callable[[list[str], str], tuple[int, str]]  # (argv, cwd) -> (returncode, output)


def hostrun(argv: list[str], cwd: str) -> tuple[int, str]:
    p = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=900, check=False)
    return p.returncode, (p.stdout or "") + (p.stderr or "")


class GhPublisher:
    """Commit the worktree as the factory, push the task branch, open a DRAFT PR. Ready-for-review and merge are a person's."""

    def __init__(self, run: Run, base: str):
        self.run, self.base = run, base

    def _ok(self, argv: list[str], cwd: str) -> str:
        rc, out = self.run(argv, cwd)
        if rc != 0:
            raise RuntimeError(f"{' '.join(argv[:2])} failed: {out.strip()[-200:]}")
        return out

    def open_draft_pr(self, task: Task, title: str, body: str) -> str:
        wt = task.worktree
        self._ok(["git", "add", "-A"], wt)
        self._ok(["git", "-c", "user.name=factory", "-c", "user.email=factory@localhost", "commit", "-q", "-m", title], wt)
        self._ok(["git", "push", "-q", "-u", "origin", task.branch], wt)
        task.head = self._ok(["git", "rev-parse", "HEAD"], wt).strip()
        out = self._ok(
            ["gh", "pr", "create", "--draft", "--base", self.base, "--head", task.branch, "--title", title, "--body", body], wt
        )
        urls = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("http")]
        if not urls:
            raise RuntimeError("gh did not print the PR url")
        return urls[-1]


def ci_result(rollup: list[dict]) -> str:
    """passed | failed | pending, from `statusCheckRollup`. No checks at all counts as passed: the repo has no CI to wait for."""
    states = []
    for c in rollup or []:
        if c.get("status") and c["status"] != "COMPLETED":  # a check run still queued or running
            states.append("pending")
            continue
        r = (c.get("conclusion") or c.get("state") or "").upper()
        states.append(
            "passed" if r in ("SUCCESS", "NEUTRAL", "SKIPPED") else "pending" if r in ("", "PENDING", "EXPECTED") else "failed"
        )
    return "failed" if "failed" in states else "pending" if "pending" in states else "passed"


def watch_once(store: TaskStore, pipeline_for, run: Run = hostrun) -> list[str]:
    """One poll over every open PR. Returns what it did, for the log. Errors on one PR never stop the others."""
    done: list[str] = []
    for t in store.all():
        if t.state not in (State.IN_REVIEW, State.READY) or not t.pr_url:
            continue
        pl = pipeline_for(t.repo)
        try:
            rc, out = run(
                ["gh", "pr", "view", t.pr_url, "--json", "state,mergedBy,statusCheckRollup,headRefOid"], str(pl.d.cfg.repo)
            )
            info = json.loads(out) if rc == 0 else None
            if not isinstance(info, dict):
                continue
            if t.head and info.get("headRefOid") and info["headRefOid"] != t.head and not t.human_edits:
                t.human_edits = True  # someone pushed to the branch: not "merged without human edits"
                store.save(t)
            state = info.get("state")
            if state == "MERGED":
                login = (info.get("mergedBy") or {}).get("login", "")
                if t.state is State.IN_REVIEW:
                    store.transition(t, State.READY, FACTORY)  # merged before CI was recorded
                pl.record_merge(t.id, from_login(login))
                done.append(f"{t.id}: merged by {login}")
            elif state == "CLOSED":
                store.transition(t, State.CLOSED, FACTORY, reason="PR closed without merging")
                pl.d.claims.release(t.id)
                done.append(f"{t.id}: closed")
            else:
                res = ci_result(info.get("statusCheckRollup", []))
                if res != "pending" and res != t.ci:
                    t.ci = res
                    store.save(t)
                    pl.on_ci(t.id, res == "passed")
                    done.append(f"{t.id}: ci {res}")
        except Exception as exc:  # noqa: BLE001 - one bad PR (a bot merger, a vanished PR) must not stop the loop
            done.append(f"{t.id}: {type(exc).__name__}: {str(exc)[:120]}")
    return done
