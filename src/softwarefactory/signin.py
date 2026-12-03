"""Subscription sign-in, kept out of the config and out of git. The Claude token (from `claude setup-token`) lives in one file in the state
directory, mode 0600; Codex keeps its own login in `~/.codex`. API keys are never read: only the names below are ever loaded."""

from __future__ import annotations

import os
from pathlib import Path

FILE = "sign-in.env"
NAMES = ("CLAUDE_CODE_OAUTH_TOKEN",)  # the only variable this file may set


def load(state_dir: str | Path, env=None) -> None:
    """Put the saved token into the environment unless one is already set there."""
    env = os.environ if env is None else env
    try:
        lines = (Path(state_dir) / FILE).read_text().splitlines()
    except FileNotFoundError:
        return
    for ln in lines:
        name, _, value = ln.partition("=")
        if name.strip() in NAMES and value.strip() and not env.get(name.strip()):
            env[name.strip()] = value.strip()


def save(state_dir: str | Path, token: str) -> Path:
    p = Path(state_dir) / FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(f"CLAUDE_CODE_OAUTH_TOKEN={token.strip()}\n")
    p.chmod(0o600)
    return p
