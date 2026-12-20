"""The task state machine, shown in the chat thread: decided -> planned -> claimed -> in review -> ready -> merged. A failed review or
failed checks send a task from in review back to claimed (the rework loop); anything non-final can escalate to a person. Nothing
here merges: `merged` is only ever recorded, and only with a human actor (SAFETY.md rule 1)."""

from __future__ import annotations

import json
import os
import re
import time
import uuid
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from pathlib import Path

from .actors import Actor, require_human
from .audit import AuditLog
from .triggers import Trigger


class State(StrEnum):
    DECIDED = "decided"
    PLANNED = "planned"
    CLAIMED = "claimed"
    IN_REVIEW = "in_review"
    READY = "ready"
    MERGED = "merged"
    ESCALATED = "escalated"
    CLOSED = "closed"


FINAL = {State.MERGED, State.CLOSED, State.ESCALATED}
ALLOWED: dict[State, set[State]] = {
    State.DECIDED: {State.PLANNED},
    State.PLANNED: {State.CLAIMED},
    State.CLAIMED: {State.IN_REVIEW},
    State.IN_REVIEW: {State.CLAIMED, State.READY},  # back to claimed = a rework round
    State.READY: {State.MERGED, State.CLAIMED},  # a person asked for changes
}
for _s in (State.DECIDED, State.PLANNED, State.CLAIMED, State.IN_REVIEW, State.READY):
    ALLOWED[_s] = ALLOWED[_s] | {State.ESCALATED, State.CLOSED}


class TransitionError(ValueError):
    pass


@dataclass
class Task:
    id: str
    trigger: dict
    title: str
    state: State = State.DECIDED
    rework_rounds: int = 0
    branch: str = ""
    worktree: str = ""
    pr_url: str = ""
    escalation: list[str] = field(default_factory=list)
    human_edits: bool = False  # a person pushed to the PR branch: not "merged without human edits"
    created: float = 0.0
    pr_opened: float = 0.0
    updated: float = 0.0
    repo: str = ""  # the registered repo this task works on (repos.py)
    request: str = ""  # the full request text, so an answer in chat can resume the task
    awaiting: str = ""  # set on an escalation that a person's chat answer can resolve (questions, a spec to approve)
    head: str = ""  # the commit Kiln pushed; a different head on the PR means a person pushed
    ci: str = ""  # last CI result reported: passed | failed
    changes_at: str = ""  # when a person last asked for changes on the PR that Kiln already reworked
    parked: dict = field(
        default_factory=dict
    )  # planned but its files are claimed by another task: what to build once they are free
    # Project -> Feature -> Task -> Session -> Worktree (SAFETY.md rule 11). A task is one execution: one Claude Code session, kept for
    # all its stages and run only in its own worktree; never handed to another task. The project is `repo`; its shared knowledge
    # lives in the repository (CLAUDE.md, .kiln/conventions.md), never in a session.
    session: str = ""  # this execution's Claude Code session: resumed by every stage, only inside `worktree`
    feature: str = ""  # the feature this execution belongs to: the id of the task it started from (its own id when not split)
    summary: str = ""  # the session's latest SUMMARY block: decisions, requirements, done, open. What a restart starts from
    kind: str = ""  # bug | feature | chore, as the work session reported it
    context: int = 0  # tokens the session's last turn read: over pipeline.COMPACT_AT, it is compacted before the next stage
    running: bool = False  # set while Kiln works on it: still set at start-up means Kiln stopped mid-way (recover)


FILLER = {
    "a",
    "an",
    "the",
    "and",
    "or",
    "to",
    "of",
    "for",
    "in",
    "on",
    "me",
    "we",
    "us",
    "can",
    "please",
    "pls",
    "factory",
    "i",
    "you",
    "it",
    "is",
    "be",
}


def slug(text: str, words: int = 5) -> str:
    """A readable id for the worktree folder and the `kiln/<id>` branch: the request's first words, `fix-cart-shipping`."""
    kept = [w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in FILLER][:words]
    return "-".join(kept)[:40].strip("-") or "task"


class TaskStore:
    def __init__(self, root: str | Path, audit: AuditLog, clock=time.time):
        self.root, self.audit, self._clock = Path(root), audit, clock
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, task_id: str) -> Path:
        return self.root / f"{task_id}.json"

    def save(self, t: Task) -> None:
        t.updated = self._clock()
        tmp = self._path(t.id).with_suffix(".tmp")
        tmp.write_text(json.dumps(asdict(t), indent=1))
        os.replace(tmp, self._path(t.id))

    def get(self, task_id: str) -> Task:
        d = json.loads(self._path(task_id).read_text())
        return Task(**{**d, "state": State(d["state"])})

    def all(self) -> list[Task]:
        return sorted((self.get(p.stem) for p in self.root.glob("*.json")), key=lambda t: t.created)

    def create(self, trigger: Trigger, title: str, feature: str = "") -> tuple[Task, bool]:
        """(task, created). The same trigger key never starts a second open task: it returns the existing one."""
        for t in self.all():
            if t.trigger["key"] == trigger.key and t.state not in FINAL:
                return t, False
        t = Task(
            id=f"{slug(title)}-{uuid.uuid4().hex[:4]}",
            trigger={"source": trigger.source, "key": trigger.key, "actor": trigger.actor.id, "thread": trigger.thread},
            title=title[:200],
            request=trigger.text[:8000],
            repo=trigger.repo,
            created=self._clock(),
        )
        t.feature = feature or t.id
        self.save(t)
        self.audit.append("task.created", t.id, trigger.actor, source=trigger.source, key=trigger.key)
        return t, True

    def transition(self, t: Task, new: State, actor: Actor, **data) -> Task:
        if new not in ALLOWED.get(t.state, set()):
            raise TransitionError(f"{t.state} -> {new} is not allowed")
        if new is State.MERGED:
            require_human(actor, "recording a merge")  # a bot or a twin can never be the one who merged
        if t.state is State.IN_REVIEW and new is State.CLAIMED:
            t.rework_rounds += 1
        old, t.state = t.state, new
        self.save(t)
        self.audit.append("task.state", t.id, actor, frm=old.value, to=new.value, **data)
        return t

    def escalate(self, t: Task, reasons: list[str], actor: Actor, awaiting: str = "") -> Task:
        t.escalation, t.awaiting = list(reasons), awaiting
        return self.transition(t, State.ESCALATED, actor, reasons=reasons)
