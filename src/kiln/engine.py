"""Where agents run: on this machine with the person's own Claude Code and Codex (`agent_runtime = "host"`, hostagent.py), or in the
sandbox container (Docker via OrbStack, egress allowlist proxy, no secrets: sandbox/runner.py)."""

from __future__ import annotations

from .agents import AgentRunner
from .sandbox import runner


def sandboxed_runner(role: str, cfg=None) -> AgentRunner:
    """The agent for `role`. In the sandbox every role but implement/rework/chat mounts the workspace read-only. The reviewer runs on a
    different agent and model when `reviewer_agent` / `reviewer_model` say so (a second family catches what the first misses)."""
    if cfg is None or cfg.agent_runtime == "host":
        from .hostagent import HostRunner

        make, image = HostRunner, runner.IMAGE
    else:
        make, image = runner.SandboxRunner, runner.repo_image(cfg.repo) if cfg.sandbox_requirements else runner.IMAGE
    from .config import CHAT_ROLES

    models = cfg.models if cfg is not None else {}
    if role == "review":  # Codex only: Claude builds, a different model family reviews
        return make(
            role, agent="codex", model=models.get("review") or (cfg.reviewer_model if cfg is not None else None), image=image
        )
    return make(role, image=image, model=models.get("chat" if role in CHAT_ROLES else "build"))


def doctor(runtime: str = "host") -> tuple[bool, str]:
    """(ok, detail): Claude Code is installed here, or OrbStack/Docker answers and the sandbox image is built."""
    if runtime == "host":
        from .hostagent import check

        return check()
    return runner.check()
