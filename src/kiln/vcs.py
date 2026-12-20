"""Where the PRs live, chosen by config like the chat platform (`vcs = "github"`, PLAN_TWIN.md phase 5, T14). Everything else in Kiln
talks to a `Vcs`: open a draft PR, push, post a review round, read people's open asks, mark it ready, and read its state for the watcher.
None of them can merge.

shortcut: GitHub only. Azure DevOps and Bitbucket plug in here behind the same interface, and the plan builds them after GitHub has run
live end to end; until then, choosing them is a config error rather than an untested adapter."""

from __future__ import annotations

from typing import Protocol

from .config import Config, ConfigError
from .github import GhPublisher, Run
from .tasks import Task

KINDS = ("github", "azure", "bitbucket")


class Vcs(Protocol):
    def open_draft_pr(self, task: Task, title: str, body: str) -> str: ...
    def push(self, task: Task, message: str) -> None: ...
    def post_review(self, task: Task, rev, round_no: int) -> None: ...
    def unresolved(self, task: Task) -> list[str]: ...
    def mark_ready(self, task: Task) -> None: ...
    def view(self, url: str, cwd: str) -> dict | None:
        """{state: OPEN|MERGED|CLOSED, merged_by, ci: passed|failed|pending, head, changes_at}, or None when unreadable."""


def build(cfg: Config, run: Run) -> Vcs:
    if cfg.vcs == "github":
        return GhPublisher(run, cfg.base_branch, cfg.reviewer_agent)
    raise ConfigError(
        f'vcs = {cfg.vcs!r} is planned (PLAN_TWIN.md phase 5) and comes after GitHub has run live; use "github" for now'
    )
