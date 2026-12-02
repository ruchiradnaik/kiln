"""Which repository a request is about. The factory knows its registered repos (`[repos.<name>]` in factory.toml); a request names one
(`repo:api` or the name as a word), or there is only one, or a person is asked. A guess is never made: a wrong repo wastes a whole task."""

from __future__ import annotations

import re

from .config import Config


def route(text: str, cfg: Config) -> str | None:
    """The repo name this request is about, or None when it is unclear (the caller asks a person)."""
    repos = cfg.registry()
    if len(repos) == 1:
        return next(iter(repos))
    low = text.lower()
    if m := re.search(r"\brepo:([\w.-]+)", low):
        return m.group(1) if m.group(1) in repos else None
    named = [n for n in repos if re.search(rf"(?<![\w-]){re.escape(n.lower())}(?![\w-])", low)]
    return named[0] if len(named) == 1 else None


def question(cfg: Config) -> str:
    return "Which repo is this for? Reply `@factory repo:<name>` with one of:\n" + "\n".join(
        f"- {n}: {r.description or '(no description)'}" for n, r in cfg.registry().items()
    )
