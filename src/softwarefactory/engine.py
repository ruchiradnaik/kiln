"""The sandbox engine (Docker via OrbStack, egress allowlist proxy, no secrets): see sandbox/runner.py."""

from __future__ import annotations

from .agents import AgentRunner
from .sandbox import runner


def sandboxed_runner(role: str, cfg=None) -> AgentRunner:
    """The agent for `role` inside the sandbox container. Every role but implement/rework mounts the workspace read-only. The reviewer
    runs on a different agent and model when `reviewer_agent` / `reviewer_model` say so (a second family catches what the first misses)."""
    if cfg is not None and role == "review":
        return runner.SandboxRunner(role, agent=cfg.reviewer_agent, model=cfg.reviewer_model)
    return runner.SandboxRunner(role)


def doctor() -> tuple[bool, str]:
    """(ok, detail): OrbStack/Docker answers and the sandbox image is built."""
    return runner.check()
