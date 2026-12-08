"""The agent boundary. `AgentRunner` is what sandbox.runner.SandboxRunner (Claude Code in the network-isolated container, no secrets,
allowlisted egress) and the test FakeAgent both implement; see engine.py. Every call is a fresh session."""

from __future__ import annotations

from typing import Protocol

# What an agent may be handed. Anything not named here (tokens, keys, the home directory) never reaches the sandbox: SAFETY.md rule 5.
SAFE_ENV = ("PATH", "LANG", "TZ")
SECRET_NAMES = ("TOKEN", "SECRET", "KEY", "PASSWORD", "PEM", "CREDENTIAL")


class AgentError(RuntimeError):
    """The runner timed out, hit its cost cap, or failed."""


class AgentRunner(Protocol):
    def run(self, prompt: str, *, allowed_tools: tuple[str, ...], timeout_s: int, max_cost_usd: float, cwd: str) -> str:
        """The model's final text. Raise AgentError (or any exception) on failure: callers fail closed."""


def assert_no_secrets(env: dict[str, str]) -> dict[str, str]:
    """The environment an agent process gets: names that look like credentials are refused outright, not filtered quietly."""
    bad = [k for k in env if any(s in k.upper() for s in SECRET_NAMES)]
    if bad:
        raise AgentError(f"refusing to pass credential-looking variables to the sandbox: {', '.join(sorted(bad))}")
    return env


class FakeAgent:
    """Scripted answers by role, for tests and the offline demo. Records every call (the prompt, the cwd)."""

    def __init__(self, *answers: str | Exception):
        self.answers, self.calls = list(answers), []

    def run(self, prompt, *, allowed_tools, timeout_s, max_cost_usd, cwd, **extra):
        self.calls.append({"prompt": prompt, "tools": allowed_tools, "cwd": cwd, **extra})
        self.session_id = extra.get("resume") or f"s{len(self.calls)}"
        a = self.answers.pop(0)
        if isinstance(a, Exception):
            raise a
        return a(cwd) if callable(a) else a
