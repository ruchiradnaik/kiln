"""The secrets the factory keeps for you, out of the config and out of git: the Claude subscription token, and the chat platform's own
secrets (webhook URL, signing secret, bot token, app password). One file in the state directory, mode 0600. Codex keeps its own login in
`~/.codex`. API keys are never read: only the names allowed below are ever loaded or saved."""

from __future__ import annotations

import os
from pathlib import Path

FILE = "sign-in.env"


def allowed(name: str) -> bool:
    """The Claude token, or a variable the factory itself names (FACTORY_...). Nothing else, so no API key can ride along."""
    return name == "CLAUDE_CODE_OAUTH_TOKEN" or (name.startswith("FACTORY_") and name.replace("_", "").isalnum())


def _read(state_dir: str | Path) -> dict[str, str]:
    try:
        lines = (Path(state_dir) / FILE).read_text().splitlines()
    except FileNotFoundError:
        return {}
    pairs = (ln.partition("=") for ln in lines)
    return {n.strip(): v.strip() for n, _, v in pairs if allowed(n.strip()) and v.strip()}


def load(state_dir: str | Path, env=None) -> None:
    """Put the saved secrets into the environment unless the variable is already set there."""
    env = os.environ if env is None else env
    for name, value in _read(state_dir).items():
        if not env.get(name):
            env[name] = value


def save(state_dir: str | Path, name: str, value: str) -> Path:
    if not allowed(name) or not value.strip() or "\n" in value:
        raise ValueError(f"cannot save {name!r}")
    v = value.strip()
    if any(len(v) % k == 0 and v == v[: len(v) // k] * k for k in (2, 3, 4)):
        raise ValueError(f"{name} looks pasted more than once; paste it once")  # a live sign-in saved one token three times over
    p = Path(state_dir) / FILE
    p.parent.mkdir(parents=True, exist_ok=True)
    data = {**_read(state_dir), name: value.strip()}
    fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("".join(f"{k}={v}\n" for k, v in data.items()))
    p.chmod(0o600)
    return p


def saved(state_dir: str | Path) -> list[str]:
    """Names only, never values: what the UI shows as "saved"."""
    return sorted(_read(state_dir))
