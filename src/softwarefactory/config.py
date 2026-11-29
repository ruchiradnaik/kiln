"""Factory settings, from `factory.toml`. Everything here is set by the operator, never by an agent: scope limits, escalation rules and
the rework cap are read by code, and no skill or model output can change them (SAFETY.md rule 6)."""

from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path

HARD_MAX_ROUNDS = 5  # whatever the file says, a task never reworks more than this before a human steps in


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Scope:
    max_files: int = 15
    max_added_lines: int = 400


@dataclass(frozen=True)
class Config:
    repo: Path
    state_dir: Path
    base_branch: str = "main"
    max_rework_rounds: int = 3  # N: open question in OPEN_QUESTIONS.md
    twin_rounds: int = 2  # a twin thread is capped, then it posts one proposal
    triage_min_confidence: float = 0.7
    triggerers: tuple[str, ...] = ()  # chat user ids allowed to say "@factory build X"; empty: nobody (fail closed)
    scope: Scope = field(default_factory=Scope)
    extra_protected: tuple[str, ...] = ()  # globs ADDED to the built-in escalation rules (gate.py); built-ins cannot be removed
    external_checks: tuple[tuple[str, ...], ...] = ()  # argv run in the worktree, e.g. ("pre-commit", "run", "--all-files")
    test_command: tuple[
        str, ...
    ] = ()  # e.g. ("pytest", "-q"): when set, a bug fix must add tests that are red without it and green with it
    reviewer_model: str | None = None  # open question: different model for the reviewer?
    chat_platform: str = "slack"


def load(path: str | Path) -> Config:
    p = Path(path)
    try:
        raw = tomllib.loads(p.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{p}: {exc}") from None
    if raw.get("auto_merge"):
        raise ConfigError("auto_merge is never allowed: a human merges every PR")
    if "repo" not in raw:
        raise ConfigError(f"{p}: `repo` (path of the repository) is required")
    rounds = int(raw.get("max_rework_rounds", 3))
    if not 0 <= rounds <= HARD_MAX_ROUNDS:
        raise ConfigError(f"max_rework_rounds must be 0..{HARD_MAX_ROUNDS}")
    base = p.parent
    return Config(
        repo=(base / raw["repo"]).resolve(),
        state_dir=(base / raw.get("state_dir", ".factory-state")).resolve(),
        base_branch=raw.get("base_branch", "main"),
        max_rework_rounds=rounds,
        twin_rounds=int(raw.get("twin_rounds", 2)),
        triage_min_confidence=float(raw.get("triage_min_confidence", 0.7)),
        triggerers=tuple(raw.get("triggerers", ())),
        scope=Scope(**raw.get("scope", {})),
        extra_protected=tuple(raw.get("extra_protected", ())),
        external_checks=tuple(tuple(c) for c in raw.get("external_checks", ())),
        test_command=tuple(raw.get("test_command", ())),
        reviewer_model=raw.get("reviewer_model"),
        chat_platform=raw.get("chat_platform", "slack"),
    )
