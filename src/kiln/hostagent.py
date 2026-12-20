"""Agents on this machine (`agent_runtime = "host"`, the default): the person's own Claude Code and Codex CLIs, run in the task worktree
with their own login, settings, skills, plugins and MCP servers. No container, no OrbStack or Docker. What still bounds a session:

* Tools: Claude Code runs in `dontAsk` mode, so only the tools Kiln allows run. Writing roles (implement, rework, chat) also get the
  shell, the web and subagents. Pushing, merging and marking ready are denied by name: Kiln itself pushes, and a person merges (rule 1).
* Environment: the person's own, minus every credential-looking variable (Kiln's chat secrets, GH_TOKEN, ...), except the Claude
  sign-in token. The CLIs' own logins (keychain, ~/.codex) still work.
* Codex reviews in its own `read-only` sandbox, as one throw-away (`--ephemeral`) session.

Weaker than the container (SAFETY.md rule 5): the session can read the person's files, and a denied command can be reached another way.
`agent_runtime = "sandbox"` gives back the container."""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

from .agents import SECRET_NAMES
from .sandbox import runner
from .sandbox.runner import SandboxError, SandboxRunner

KEEP = ("CLAUDE_CODE_OAUTH_TOKEN",)  # the one credential the agent itself needs, when the person signed in with a token
# Writing roles get what Claude Code usually has, beyond the pipeline's own list.
EXTRA = ("Bash", "WebFetch", "WebSearch", "Task", "TodoWrite")
# shortcut: matched on the command's start, so `sh -c "git push"` is not caught; the pipeline's gate and a person's merge still hold.
# The person's own Claude Code loads their CLAUDE.md, hooks, plugins and skills: a live "say hi" cost $0.22-0.46 before any work.
# shortcut: a flat allowance on top of each role's cap; measure per role if host runs keep stopping on the budget.
HOST_OVERHEAD_USD = 1.0
DENY = ("Bash(git push:*)", "Bash(gh pr merge:*)", "Bash(gh pr ready:*)", "Bash(gh pr review:*)", "Bash(gh api:*)")


HERE = (
    Path(__file__).resolve().parent
)  # the package is the plugin: .claude-plugin/plugin.json and skills/ (the review skill is Codex's)
# Kiln's skills reach Claude Code as the `kiln` plugin from the `kiln` marketplace (the public repo), as anyone can install them by hand.
MARKETPLACE, PLUGIN = "ruchiradnaik/kiln", "kiln@kiln"
_plugin: list[Path] = []


def skills_installed(execute=subprocess.run) -> bool:
    """The kiln plugin is installed and enabled in this person's Claude Code."""
    try:
        out = execute(["claude", "plugin", "list", "--json"], capture_output=True, text=True, check=False, timeout=30)
        return any(p.get("id") == PLUGIN and p.get("enabled", True) for p in json.loads(out.stdout or "[]"))
    except (OSError, subprocess.TimeoutExpired, ValueError, AttributeError, TypeError):
        return False


def install_skills(execute=subprocess.run) -> int:
    """Add the kiln marketplace (or refresh it) and install the kiln plugin, as `claude plugin` does by hand. Setup runs this."""
    add = execute(["claude", "plugin", "marketplace", "add", MARKETPLACE], check=False)
    if add.returncode != 0:  # already added: bring it up to date instead
        execute(["claude", "plugin", "marketplace", "update", "kiln"], check=False)
    return execute(["claude", "plugin", "install", PLUGIN, "--yes"], check=False).returncode


def plugin_dir(execute=subprocess.run) -> Path | None:
    """None when the kiln plugin is installed (Claude Code loads it); else the package's own copy, for --plugin-dir. Asked once per process."""
    if not _plugin:
        _plugin.append(Path() if skills_installed(execute) else HERE)
    return None if _plugin[0] == Path() else _plugin[0]


def skill_ref(*names: str) -> str:
    """What a host prompt says in place of the skills' text: the plugin already has them."""
    return (
        f"Use the {', then the '.join(f'kiln:{n}' for n in names)} skill{'s' if len(names) > 1 else ''} (Skill tool) and follow "
        "it exactly: answer in the format it asks for."
    )


def host_env(env) -> dict[str, str]:
    """The environment an agent gets here: the person's own, without credentials but the Claude sign-in."""
    return {k: v for k, v in env.items() if k in KEEP or not any(s in k.upper() for s in SECRET_NAMES)}


def signed_in(env=None, execute=subprocess.run, which=shutil.which) -> str:
    """How Claude Code will sign in here: the token's name, "claude login", or "" for nothing."""
    if who := runner.reviewer_auth("claude", env):
        return who
    if not which("claude"):
        return ""
    try:
        out = execute(["claude", "auth", "status"], capture_output=True, text=True, check=False, timeout=20).stdout or ""
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return "claude login" if '"loggedIn": true' in out else ""


def check(env=None, execute=subprocess.run, which=shutil.which) -> tuple[bool, str]:
    """(ok, detail) for the machine check: Claude Code is installed here."""
    path = which("claude")
    return (
        (True, f"Claude Code at {path}, runs on this machine")
        if path
        else (False, "Claude Code is missing: npm install -g @anthropic-ai/claude-code")
    )


class HostRunner(SandboxRunner):
    """An AgentRunner whose CLI runs on this machine. Same roles, answers and audit as SandboxRunner. `resumes`: the pipeline may
    continue one Claude session across a task's stages (SAFETY.md rule 4)."""

    resumes = True
    plugin: Path | None = None  # tests point this at a folder of their own

    def run(self, prompt, *, allowed_tools, timeout_s, max_cost_usd, cwd, sessions=None, resume="", on_step=None, uploads=None):
        """`sessions` is unused: Claude Code keeps its sessions in ~/.claude, where `resume` finds them."""
        workspace, home = Path(cwd).resolve(), Path.home().resolve()
        if not workspace.is_dir() or workspace == home or workspace in home.parents:
            raise SandboxError("the workspace must be the task worktree, not the home directory or a parent of it")
        env = host_env(self.env)
        if self.agent == "codex":
            if not runner.codex_login(self.env):
                raise SandboxError("no Codex sign-in: run `codex login` (API keys are not used)")
            cmd = ["codex", "exec", "--sandbox", "read-only", "--ephemeral", "--skip-git-repo-check", "-C", str(workspace),
                   *(["-m", self.model] if self.model else []), "--", prompt]  # fmt: skip
        else:
            tools = (*dict.fromkeys((*allowed_tools, "Skill", *(EXTRA if self.role in runner.WRITABLE else ()))),)
            local = self.plugin or plugin_dir()
            extra = ("--disallowed-tools", ",".join(DENY), *(("--plugin-dir", str(local)) if local else ()))
            if uploads:  # the chat says "in /uploads", the container's path
                extra += ("--add-dir", str(uploads))
                prompt += f"\n\n(/uploads is {uploads} on this machine.)"
            cmd = runner.claude_command(
                prompt, tools, max_cost_usd + HOST_OVERHEAD_USD, self.model, resume, bool(on_step), mode="dontAsk", extra=extra
            )
        try:
            proc = (
                self._stream(cmd, timeout_s, on_step, env=env, cwd=str(workspace))
                if on_step and self.agent == "claude"
                else self._exec(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=timeout_s,
                    check=False,
                    env=env,
                    cwd=str(workspace),
                    stdin=subprocess.DEVNULL,
                )  # `claude -p` reads stdin: under the app it is the bridge's pipe
            )
        except subprocess.TimeoutExpired:
            raise SandboxError(f"timed out after {timeout_s}s") from None
        except OSError as exc:
            raise SandboxError(f"could not start {cmd[0]}: {exc.strerror}") from None
        return runner.parse_codex_result(proc) if self.agent == "codex" else self._claude_result(proc)


if __name__ == "__main__":  # setup's "skills" job
    sys.exit(install_skills())
