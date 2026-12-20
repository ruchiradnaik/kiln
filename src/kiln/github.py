"""GitHub, through the `gh` CLI on the machine Kiln runs on (its login, never the sandbox's; the GitHub App bot in a team install):
open the draft PR, post each review round on it, mark it ready when the review is clean, then watch it. The watcher turns what happens on
GitHub into task events: CI passed or failed, a person pushed to the branch, a person asked for changes, a person merged or closed.
Nothing here can merge: it only reads who did."""

from __future__ import annotations

import json
import os
import re
import subprocess
from collections.abc import Callable

from .actors import FACTORY, from_login
from .tasks import State, Task, TaskStore

Run = Callable[[list[str], str], tuple[int, str]]  # (argv, cwd) -> (returncode, output)


def hostrun(argv: list[str], cwd: str) -> tuple[int, str]:
    from .sandbox.runner import NO_CACHE_ENV

    p = subprocess.run(
        argv, cwd=cwd, capture_output=True, text=True, timeout=900, check=False, env={**os.environ, **NO_CACHE_ENV}
    )
    return p.returncode, (p.stdout or "") + (p.stderr or "")


class GhPublisher:
    """Commit the worktree as Kiln, push the task branch, open a DRAFT PR. Ready-for-review and merge are a person's."""

    def __init__(self, run: Run, base: str, reviewer: str = "codex"):
        self.run, self.base, self.reviewer = run, base, reviewer

    def _ok(self, argv: list[str], cwd: str) -> str:
        rc, out = self.run(argv, cwd)
        if rc != 0:
            raise RuntimeError(f"{' '.join(argv[:2])} failed: {out.strip()[-200:]}")
        return out

    def open_draft_pr(self, task: Task, title: str, body: str) -> str:
        wt = task.worktree
        self._ok(["git", "add", "-A"], wt)
        self._ok(["git", "-c", "user.name=kiln", "-c", "user.email=kiln@localhost", "commit", "-q", "-m", title], wt)
        self._ok(["git", "push", "-q", "-u", "origin", task.branch], wt)
        task.head = self._ok(["git", "rev-parse", "HEAD"], wt).strip()
        out = self._ok(
            ["gh", "pr", "create", "--draft", "--base", self.base, "--head", task.branch, "--title", title, "--body", body], wt
        )
        urls = [ln.strip() for ln in out.splitlines() if ln.strip().startswith("http")]
        if not urls:
            raise RuntimeError("gh did not print the PR url")
        return urls[-1]

    def push(self, task: Task, message: str) -> None:
        wt = task.worktree
        self._ok(["git", "add", "-A"], wt)
        rc, _ = self.run(["git", "diff", "--cached", "--quiet"], wt)
        if rc != 0:  # something to commit
            self._ok(["git", "-c", "user.name=kiln", "-c", "user.email=kiln@localhost", "commit", "-q", "-m", message], wt)
        self._ok(["git", "push", "-q", "origin", task.branch], wt)
        task.head = self._ok(["git", "rev-parse", "HEAD"], wt).strip()

    def post_review(self, task: Task, rev, round_no: int) -> None:
        self._ok(
            ["gh", "pr", "review", task.pr_url, "--comment", "--body", review_body(rev, round_no, self.reviewer)], task.worktree
        )

    def unresolved(self, task: Task) -> list[str]:
        owner, name, number = pr_parts(task.pr_url)
        out = self._ok(["gh", "api", "graphql", "-f", f"query={UNRESOLVED}", "-F", f"owner={owner}", "-F", f"name={name}",
                        "-F", f"number={number}"], task.worktree)  # fmt: skip
        return parse_unresolved(json.loads(out))

    def mark_ready(self, task: Task) -> None:
        self._ok(["gh", "pr", "ready", task.pr_url], task.worktree)

    def view(self, url: str, cwd: str) -> dict | None:
        """The PR as the watcher needs it, in the Vcs shape: state OPEN|MERGED|CLOSED, merged_by, ci, head, changes_at. None if unreadable."""
        rc, out = self.run(["gh", "pr", "view", url, "--json", "state,mergedBy,statusCheckRollup,headRefOid,reviews"], cwd)
        info = json.loads(out) if rc == 0 else None
        if not isinstance(info, dict):
            return None
        return {
            "state": info.get("state", ""),
            "merged_by": (info.get("mergedBy") or {}).get("login", ""),
            "ci": ci_result(info.get("statusCheckRollup", [])),
            "head": info.get("headRefOid", ""),
            "changes_at": changes_requested_at(info.get("reviews", [])),
        }


REVIEWER = "Codex review"  # T9: the bot posts, every comment says whose review it is (`reviewer_agent`)

UNRESOLVED = """query($owner: String!, $name: String!, $number: Int!) { repository(owner: $owner, name: $name) { pullRequest(number: $number) {
  reviewThreads(first: 100) { nodes { isResolved comments(first: 1) { nodes { author { login } path body } } } }
  reviews(last: 20, states: CHANGES_REQUESTED) { nodes { author { login } body submittedAt } } } } }"""


def pr_parts(url: str) -> tuple[str, str, str]:
    m = re.match(r"https://[^/]+/([^/]+)/([^/]+)/pull/(\d+)", url)
    if not m:
        raise ValueError(f"not a pull request url: {url}")
    return m.group(1), m.group(2), m.group(3)


def review_body(rev, round_no: int, reviewer: str = "codex") -> str:
    rows = [f"- `{f.id}` **{f.severity}** `{f.file or '-'}`: {f.summary}" for f in rev.findings] or ["No findings."]
    who = REVIEWER if reviewer == "codex" else f"{reviewer.capitalize()} review"
    return f"**{who}**, round {round_no}: {rev.verdict}\n\n" + "\n".join(rows) + "\n\n_Posted by Kiln bot for the reviewer._"


def _bot(login: str) -> bool:
    return login.lower().endswith("[bot]") or login == "factory"


def parse_unresolved(d: dict) -> list[str]:
    """People's open asks: unresolved threads (anyone's, ours are never threads) and "changes requested" review bodies by humans."""
    pr = ((d.get("data") or {}).get("repository") or {}).get("pullRequest") or {}
    out = []
    for t in (pr.get("reviewThreads") or {}).get("nodes", []):
        c = ((t.get("comments") or {}).get("nodes") or [{}])[0]
        if not t.get("isResolved") and c.get("body"):
            out.append(f"{(c.get('author') or {}).get('login', '?')} on {c.get('path', '-')}: {c['body'][:600]}")
    for r in (pr.get("reviews") or {}).get("nodes", []):
        who = (r.get("author") or {}).get("login", "")
        if r.get("body") and not _bot(who):
            out.append(f"{who} requested changes: {r['body'][:600]}")
    return out


def changes_requested_at(reviews: list[dict]) -> str:
    """When a person last asked for changes (ISO time, sortable), or "": bots and Kiln's own comments never count."""
    times = [
        r.get("submittedAt", "")
        for r in reviews or []
        if r.get("state") == "CHANGES_REQUESTED" and not _bot((r.get("author") or {}).get("login", ""))
    ]
    return max(times, default="")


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


def watch_once(store: TaskStore, pipeline_for, run: Run = hostrun, vcs_for=None) -> list[str]:
    """One poll over every open PR. Returns what it did, for the log. Errors on one PR never stop the others. `vcs_for(repo)` is the
    repo's Vcs (vcs.py); GitHub through `run` when not given."""
    done: list[str] = []
    for t in store.all():
        if t.state not in (State.IN_REVIEW, State.READY) or not t.pr_url:
            continue
        pl = pipeline_for(t.repo)
        try:
            info = (vcs_for(t.repo) if vcs_for else GhPublisher(run, "")).view(t.pr_url, str(pl.d.cfg.repo))
            if info is None:
                continue
            if t.head and info["head"] and info["head"] != t.head and not t.human_edits:
                t.human_edits = True  # someone pushed to the branch: not "merged without human edits"
                store.save(t)
            state = info["state"]
            if state == "MERGED":
                login = info["merged_by"]
                if t.state is State.IN_REVIEW:
                    store.transition(t, State.READY, FACTORY)  # merged before CI was recorded
                pl.record_merge(t.id, from_login(login))
                done.append(f"{t.id}: merged by {login}")
            elif state == "CLOSED":
                store.transition(t, State.CLOSED, FACTORY, reason="PR closed without merging")
                pl.d.claims.release(t.id)
                done.append(f"{t.id}: closed")
            elif (asked := info["changes_at"]) > t.changes_at:
                t.changes_at = asked
                store.save(t)
                pl.on_changes_requested(t.id)
                done.append(f"{t.id}: changes requested")
            else:
                res = info["ci"]
                if res != "pending" and res != t.ci:
                    t.ci = res
                    store.save(t)
                    pl.on_ci(t.id, res == "passed")
                    done.append(f"{t.id}: ci {res}")
        except Exception as exc:  # noqa: BLE001 - one bad PR (a bot merger, a vanished PR) must not stop the loop
            done.append(f"{t.id}: {type(exc).__name__}: {str(exc)[:120]}")
    return done
