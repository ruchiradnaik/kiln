"""Digital twins: one per developer who opted in, built from what that developer owns and how they work. A twin talks with the person who
made a request (a capped thread, every message labelled as the twin) and, once that person says go, builds it: it starts the task. It can
discuss, propose and build, nothing else: approving, merging and committing are not actions it has (SAFETY.md rules 5 and 9), and it never
decides infra, design or contract changes."""

from __future__ import annotations

import json
import re
import subprocess
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from fnmatch import fnmatch
from pathlib import Path

from .actors import Actor

TWIN_ACTIONS = frozenset({"discuss", "propose", "build"})  # build: only after the person says go (service.py)
HUMAN_ONLY_DECISIONS = ("infra", "design", "contract")  # twins never decide these; they hand them to the humans


class TwinForbidden(PermissionError):
    pass


@dataclass
class TwinProfile:
    developer: str
    consent: bool = False  # a twin exists only with its developer's yes
    owns: tuple[str, ...] = ()  # globs, from CODEOWNERS and git history
    conventions: tuple[str, ...] = ()
    preferences: tuple[str, ...] = ()
    chat_decisions: tuple[str, ...] = ()  # decisions this developer made in chat, kept current by the knowledge layer
    paused: bool = False  # `@factory twin pause`: consent stays, the twin stops acting until `resume`
    # the persona's prompt text, filled per task on the person's device and never saved here (persona.py)
    persona: str = ""

    @property
    def actor(self) -> Actor:
        return Actor("twin", self.developer)

    def perform(self, action: str) -> None:
        if action not in TWIN_ACTIONS:
            raise TwinForbidden(f"a twin cannot {action}: it only advises")


def parse_codeowners(text: str) -> list[tuple[str, tuple[str, ...]]]:
    """[(pattern, owners)] from a CODEOWNERS file; a later line wins, as on GitHub."""
    rows = []
    for ln in text.splitlines():
        parts = ln.split("#", 1)[0].split()
        if len(parts) >= 2:
            rows.append((parts[0], tuple(o.lstrip("@") for o in parts[1:])))
    return rows


def _match(pattern: str, path: str) -> bool:
    p = pattern.lstrip("/")
    return (
        fnmatch(path, p)
        or fnmatch(path, p.rstrip("/") + "/*")
        or fnmatch(path, "*/" + p)
        or (p.endswith("/") and path.startswith(p))
    )


def owners_of(path: str, codeowners: list[tuple[str, tuple[str, ...]]]) -> tuple[str, ...]:
    owners: tuple[str, ...] = ()
    for pattern, who in codeowners:
        if _match(pattern, path):
            owners = who
    return owners


def select_twins(
    files: list[str], profiles: list[TwinProfile], codeowners: list[tuple[str, tuple[str, ...]]]
) -> list[TwinProfile]:
    """The consenting developers whose code is affected: by CODEOWNERS first, else by their own ownership globs."""
    by_dev = {p.developer: p for p in profiles if p.consent}
    chosen: dict[str, TwinProfile] = {}
    for f in files:
        for dev in owners_of(f, codeowners):
            if dev in by_dev:
                chosen[dev] = by_dev[dev]
        for p in by_dev.values():
            if any(fnmatch(f, g) for g in p.owns):
                chosen[p.developer] = p
    return list(chosen.values())


def build_profile(repo: str, developer: str, codeowners: list[tuple[str, tuple[str, ...]]], run=subprocess.run) -> TwinProfile:
    """Ownership from CODEOWNERS plus the directories this developer changes most in git history. Consent stays False until given."""
    owns = [p for p, who in codeowners if developer in who]
    log = run(
        ["git", "log", "--author", developer, "--name-only", "--pretty=format:", "-n", "200"],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    top = Counter(f.rsplit("/", 1)[0] + "/*" for f in log.stdout.splitlines() if "/" in f)
    return TwinProfile(developer, False, tuple(dict.fromkeys([*owns, *[d for d, _ in top.most_common(5)]])))


@dataclass
class Debate:
    messages: list[str] = field(default_factory=list)
    proposal: str = ""
    escalate: list[str] = field(default_factory=list)


def debate(
    twins: list[TwinProfile],
    speak: Callable[[TwinProfile, list[str]], str],
    summarize: Callable[[list[str]], str],
    rounds: int,
    kind: str = "",
) -> Debate:
    """Each twin speaks once per round, for at most `rounds` rounds, then ONE proposal is posted. Infra, design and contract changes are
    not debated to a decision: they go to the humans with what the twins said."""
    out = Debate()
    for _ in range(rounds):
        for t in twins:
            t.perform("discuss")
            out.messages.append(f"[{t.actor.label}] {speak(t, out.messages)}")
    if kind in HUMAN_ONLY_DECISIONS:
        out.escalate.append(f"{kind}: twins advise, the humans decide")
    for t in twins:
        t.perform("propose")
    out.proposal = f"[twin summary] {summarize(out.messages)}"
    return out


class TwinStore:
    """Opt-in profiles on disk, one file per developer. No file, or consent false, means no twin: nothing is built about anyone who has not
    said yes, and `twin off` deletes the profile."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _path(self, dev: str):
        return self.root / (re.sub(r"[^\w.@-]", "_", dev) + ".json")

    def get(self, dev: str) -> TwinProfile | None:
        try:
            d = json.loads(self._path(dev).read_text())
        except (FileNotFoundError, ValueError):
            return None
        p = TwinProfile(**{k: tuple(v) if isinstance(v, list) else v for k, v in d.items()})
        return p if p.consent else None

    def all(self) -> list[TwinProfile]:
        return [p for f in sorted(self.root.glob("*.json")) if (p := self.get(f.stem))]

    def opt_in(self, p: TwinProfile) -> TwinProfile:
        p.consent = True
        self.root.mkdir(parents=True, exist_ok=True)
        self._path(p.developer).write_text(json.dumps({k: v for k, v in p.__dict__.items() if k != "persona"}, indent=1))
        return p

    def set_paused(self, dev: str, paused: bool) -> TwinProfile | None:
        p = self.get(dev)
        if p:
            p.paused = paused
            self.opt_in(p)
        return p

    def opt_out(self, dev: str) -> bool:
        try:
            self._path(dev).unlink()
            return True
        except FileNotFoundError:
            return False
