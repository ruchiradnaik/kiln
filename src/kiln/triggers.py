"""What can start a task: a person in chat (the front door), a GitHub issue, or an incident from the log watcher. One key per source
item, so the same thing never starts two tasks (the old pipeline's one-issue-per-incident rule)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from .actors import Actor
from .config import Config

Source = Literal["chat", "issue", "incident", "schedule", "twin"]


@dataclass(frozen=True)
class Trigger:
    source: Source
    key: str  # chat: "<platform>:<channel>:<thread>"; issue: "<repo>#<n>"; incident: the incident key
    text: str  # untrusted: anything a person or a log wrote
    actor: Actor
    thread: str = ""  # where the task's thread lives in chat
    repo: str = ""  # a registered repo name; empty = the default repo


def parse_chat_trigger(text: str, bot: str = "kiln") -> str | None:
    """`@kiln build X` -> `X`. Anything else (including a mention that is not a build request) is not a trigger."""
    m = re.match(rf"^\s*<?@(?:{re.escape(bot)}|factory)>?[\s,:]+build\s+(.+)$", text, re.I | re.S)
    return m.group(1).strip() if m and m.group(1).strip() else None


APPROVE_WORDS = frozenset({"go", "yes", "approve", "approved", "lgtm", "ok", "okay"})


def parse_command(text: str, bot: str = "kiln") -> tuple[str, str] | None:
    """`@kiln <verb> <rest>` -> (verb, rest): build, twin, repo, go, or say (any other reply in a thread). None when not addressed to us."""
    m = re.match(rf"^\s*<?@(?:{re.escape(bot)}|factory)>?[\s,:]*(.*)$", text, re.I | re.S)
    if not m or not m.group(1).strip():
        return None
    verb, _, rest = m.group(1).strip().partition(" ")
    verb, rest = verb.lower().rstrip(".!,"), rest.strip()
    if verb in ("build", "twin", "help"):
        return (verb, rest)
    if verb.startswith("repo:"):
        return ("say", m.group(1).strip())
    if verb in APPROVE_WORDS and not rest:
        return ("go", "")
    return ("say", m.group(1).strip())


def may_trigger(actor: Actor, cfg: Config) -> bool:
    """Only a listed person can start work from chat. A bot or a twin never can, and an empty list means nobody."""
    return actor.kind == "human" and actor.id in cfg.triggerers


def twin_may_start(actor: Actor, cfg: Config) -> bool:
    """An always-on twin starts work in its own name (labelled, never as its person), and only if its person may start work. The service
    checks the person's consent; this checks the twin is one and that its person is on the list."""
    return actor.kind == "twin" and actor.id in cfg.triggerers


def incident_trigger(key: str, summary: str) -> Trigger:
    """The log watcher is one more trigger: an incident opens a task like a person's request would, as Kiln's own identity."""
    from .actors import FACTORY

    return Trigger("incident", key, summary, FACTORY)
