"""The reused engine. The sandbox (Docker via OrbStack, egress allowlist proxy, no secrets), the container abstraction and the GitHub
App identity live in the shelved `selfheal` package and are imported from there, lazily, so the factory core stays stdlib-only.
Extracting them into modules of their own is tracked in OPEN_QUESTIONS.md."""

from __future__ import annotations

from .agents import AgentRunner

ROLE_TO_STEP = {"triage": "plan", "plan": "plan", "implement": "implement", "review": "reviewer", "rework": "implement"}


def _selfheal():
    try:
        from selfheal import containers, sandbox
    except ImportError:
        raise RuntimeError("the sandbox engine is `selfheal` (jevbrief-eval/): pip install -e jevbrief-eval") from None
    return containers, sandbox


def sandboxed_runner(role: str) -> AgentRunner:
    """Claude Code for `role` inside the sandbox container. plan/triage/review mount the workspace read-only, implement read-write."""
    _, sandbox = _selfheal()
    return sandbox.SandboxRunner(ROLE_TO_STEP[role])


def doctor() -> tuple[bool, str]:
    """(ok, detail): OrbStack/Docker answers and the sandbox image is built."""
    _, sandbox = _selfheal()
    return sandbox.check()
