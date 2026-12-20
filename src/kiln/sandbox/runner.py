"""Run one agent session (Claude Code) inside a container. Implements agents.AgentRunner, so the pipeline does not know it is sandboxed.

What a sandboxed session can see (asserted in tests/test_sandbox.py):
* Files: the task worktree at /workspace (read-write for `implement`, read-only for every other role) and nothing else: no home
  directory, no .env. The container root is read-only; /tmp and $HOME are tmpfs.
* Environment: only what is named here: the one Claude credential in use (passed by name, never as a value in argv), proxy settings and
  Claude Code's "no telemetry / no updates" switches.
* Network: a throw-away `--internal` network with no route out. Its only peer is an allowlist proxy container (egress_proxy.py) that
  reaches the Anthropic API host and nothing else. Refused requests are logged to <log dir>/blocked.log.
It fails closed: no engine, no image, no credential -> SandboxError, and the stage escalates.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from pathlib import Path

from ..agents import AgentError
from . import containers

IMAGE = "kiln-sandbox:latest"
ROLES = (
    "triage",
    "clarify",
    "spec",
    "decompose",
    "plan",
    "implement",
    "review",
    "rework",
    "twin",
    "diagnose",
    "chat",
    "persona",
    "intake",
    "split",
)
WRITABLE = ("implement", "rework", "chat")
# Chat sessions get these factory skills as real Claude Code skills (read-only, in the sandbox's ~/.claude/skills), so Claude Code picks one
# by its description. Not the pipeline's fixed-format skills (triage, review, twin, ...): they answer for code, not for a person.
SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills"
CHAT_SKILLS = ("debug", "verify", "implement", "maintain", "retro")
PROXY_PORT = 3128
# One entry per agent CLI the sandbox can run: how it signs in and the only hosts it may reach. Subscription sign-in only, never an API key:
# Claude Code takes the long-lived token from `claude setup-token`; Codex takes the login of `codex login` (a throw-away copy of its auth
# file is mounted). The Codex hosts are UNVERIFIED beyond auth.openai.com: a missed one shows in blocked.log.
AGENTS = {
    "claude": {"credentials": ("CLAUDE_CODE_OAUTH_TOKEN",), "hosts": ("api.anthropic.com:443",)},
    "codex": {"credentials": (), "hosts": ("chatgpt.com:443", "auth.openai.com:443", "api.openai.com:443")},
}
CREDENTIALS = AGENTS["claude"]["credentials"]
ALLOWED_HOSTS = AGENTS["claude"]["hosts"]
CODEX_HOME_IN_SANDBOX = "/codex-home"
QUIET_ENV = {
    "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
    "DISABLE_TELEMETRY": "1",
    "DISABLE_ERROR_REPORTING": "1",
    "DISABLE_AUTOUPDATER": "1",
    "DISABLE_BUG_COMMAND": "1",
}
HOME_IN_SANDBOX = "/home/sandbox"
TMPFS = ("/tmp", f"{HOME_IN_SANDBOX}:rw,mode=1777")
HERE = Path(__file__).parent
CONTAINERFILE = HERE / "templates" / "Containerfile.sandbox"
PROXY_SOURCE = HERE / "egress_proxy.py"


class SandboxError(AgentError):
    """The sandbox could not be set up or run: the caller escalates to a person."""


def log_dir(env=None) -> Path:
    env = os.environ if env is None else env
    return Path(env.get("FACTORY_SANDBOX_LOG_DIR") or Path.home() / ".kiln" / "sandbox")


def credential(env=None, agent: str = "claude") -> str:
    """The environment variable that holds the agent's sign-in token (Claude only; Codex signs in with a file, see `codex_login`)."""
    env = os.environ if env is None else env
    for name in AGENTS[agent]["credentials"]:
        if env.get(name):
            return name
    raise SandboxError("no Claude sign-in: run `claude setup-token` and set CLAUDE_CODE_OAUTH_TOKEN (API keys are not used)")


def codex_login(env=None) -> Path | None:
    """The auth file of `codex login` (a ChatGPT/Codex subscription), if there is one."""
    env = os.environ if env is None else env
    f = Path(env.get("CODEX_HOME") or Path.home() / ".codex") / "auth.json"
    return f if f.is_file() else None


def reviewer_auth(agent: str, env=None) -> str:
    """How an agent will sign in, for `kiln doctor` and the wizard: a variable name, "codex login", or "" for nothing."""
    env = os.environ if env is None else env
    if agent == "codex":
        return "codex login" if codex_login(env) else ""
    try:
        return credential(env, agent)
    except SandboxError:
        return ""


# Running tests must leave nothing in the worktree but the change: no bytecode, no pytest cache (a live run committed-to-be a .pyc and
# fed it to the red-to-green check as a "new test").
NO_CACHE_ENV = {"PYTHONDONTWRITEBYTECODE": "1", "PYTEST_ADDOPTS": "-p no:cacheprovider"}


def sandbox_env(proxy_url: str) -> dict[str, str]:
    """Every variable the container gets with a value; the credential is added by name only (see `run_argv`)."""
    return {
        "HOME": HOME_IN_SANDBOX,
        "HTTPS_PROXY": proxy_url,
        "HTTP_PROXY": proxy_url,
        "https_proxy": proxy_url,
        "http_proxy": proxy_url,
        "NO_PROXY": "",  # explicitly empty: nothing bypasses the proxy
        "no_proxy": "",
        **NO_CACHE_ENV,
        **QUIET_ENV,
    }


def proxy_argv(
    engine: containers.Engine,
    name: str,
    network: str,
    logs: Path,
    role: str,
    image: str = IMAGE,
    agent: str = "claude",
    login: bool = False,
) -> list[str]:
    """The egress proxy: no capabilities, read-only root, only the log directory mounted, started from the sandbox image."""
    command = [
        "python3",
        "/opt/egress_proxy.py",
        "--listen",
        f"0.0.0.0:{PROXY_PORT}",
        "--step",
        role,
        "--log",
        "/log/blocked.log",
    ]
    for h in AGENTS[agent]["hosts"]:
        command += ["--allow", h]
    return containers.run_argv(
        engine,
        containers.RunSpec(
            name=name,
            image=image,
            command=tuple(command),
            networks=(network, engine.default_network),
            mounts=(f"{logs}:/log",),
            tmpfs=("/tmp",),
            user="proxy",
            detach=True,
        ),
    )


def run_argv(
    engine: containers.Engine,
    name: str,
    network: str,
    role: str,
    workspace: Path,
    proxy_host: str,
    cred: str | None,
    cmd: list[str],
    image: str = IMAGE,
    codex_home: Path | None = None,
    sessions: Path | None = None,
    uploads: Path | None = None,
) -> list[str]:
    """The `run` for the agent container: one mount of the workspace, read-write only for the roles that write code. A Codex login adds a
    second: a throw-away COPY of its auth file, never the real one."""
    return containers.run_argv(
        engine,
        containers.RunSpec(
            name=name,
            image=image,
            command=tuple(cmd),
            networks=(network,),
            mounts=(
                f"{workspace}:/workspace:{'rw' if role in WRITABLE else 'ro'}",
                *([f"{codex_home}:{CODEX_HOME_IN_SANDBOX}:rw"] if codex_home else []),
                *([f"{SKILLS_DIR / s}:{HOME_IN_SANDBOX}/.claude/skills/{s}:ro" for s in CHAT_SKILLS] if role == "chat" else []),
                # one conversation's Claude Code sessions, so the next message resumes instead of re-reading the repo
                *([f"{sessions}:{HOME_IN_SANDBOX}/.claude/projects:rw"] if sessions else []),
                *([f"{uploads}:/uploads:ro"] if uploads else []),  # files the person attached in the Kiln app, read-only
            ),
            env={
                **sandbox_env(f"http://{proxy_host}:{PROXY_PORT}"),
                **({"CODEX_HOME": CODEX_HOME_IN_SANDBOX} if codex_home else {}),
            },
            env_names=(cred,)
            if cred
            else (),  # by name: the engine reads the value from its own environment, so it is never in argv
            tmpfs=TMPFS,
            workdir="/workspace",
            limits=containers.SANDBOX_LIMITS,
        ),
    )


def claude_command(
    prompt: str,
    allowed_tools,
    max_cost_usd: float,
    model: str | None = None,
    resume: str = "",
    stream: bool = False,
    mode: str = "default",
    extra: tuple[str, ...] = (),
) -> list[str]:
    """`stream`: one JSON event per line as Claude Code works (stream-json needs --verbose), so the chat can show each step live.
    `mode` and `extra` are for the host runner (hostagent.py): its permission mode, denied tools and added folders."""
    fmt = ["--output-format", "stream-json", "--verbose"] if stream else ["--output-format", "json"]
    return [
        "claude", "-p", *(["--resume", resume] if resume else []), *fmt, "--allowed-tools", ",".join(allowed_tools),
        "--permission-mode", mode, "--max-budget-usd", str(max_cost_usd), *(["--model", model] if model else []), *extra,
        "--", prompt,  # after `--`: a prompt that starts with a skill's `---` header is not an option
    ]  # fmt: skip


def codex_command(prompt: str, allowed_tools, max_cost_usd: float, model: str | None = None) -> list[str]:
    """Codex CLI, one-shot. The container is the sandbox (read-only mount for the reviewer, no route out but the allowlist), so Codex's own
    sandbox is off: it needs Landlock, which a container does not give it. `allowed_tools` and the cost cap are Claude Code options with no
    Codex equivalent; the read-only mount and the timeout are what bound it. UNVERIFIED against a live Codex: see OPEN_QUESTIONS Q5."""
    return [
        "codex",
        "exec",
        "--dangerously-bypass-approvals-and-sandbox",
        "--skip-git-repo-check",
        *(["-m", model] if model else []),
        "--",  # the prompt starts with a skill's `---` front matter, which Codex would otherwise read as an option
        prompt,
    ]


def describe(tool: dict) -> str:
    """One line for a step Claude Code takes, as a person would say it: "Reading app/orders.py"."""
    name, arg = str(tool.get("name", "")), tool.get("input") or {}
    path = str(arg.get("file_path") or arg.get("path") or "").removeprefix("/workspace/").removeprefix("/workspace")
    said = {
        "Read": f"Reading {path}",
        "Edit": f"Editing {path}",
        "MultiEdit": f"Editing {path}",
        "Write": f"Writing {path}",
        "Grep": f"Searching for {str(arg.get('pattern', ''))[:60]}",
        "Glob": f"Looking for {str(arg.get('pattern', ''))[:60]}",
        "Bash": f"Running {str(arg.get('command', ''))[:80]}",
        "Skill": f"Using the {arg.get('skill') or arg.get('name') or ''} skill",
        "TodoWrite": "Updating its plan",
    }
    return said.get(name, name).strip()


def stream_events(lines, on_step) -> dict | None:
    """Read Claude Code's stream-json: each tool call goes to `on_step` as it happens; returns the final result event."""
    result = None
    for line in lines:
        try:
            ev = json.loads(line)
        except ValueError:
            continue
        if ev.get("type") == "assistant":
            for part in (ev.get("message") or {}).get("content") or []:
                if isinstance(part, dict) and part.get("type") == "tool_use" and (step := describe(part)):
                    try:
                        on_step(step)
                    except Exception:  # noqa: BLE001 - a lost progress line must not lose the answer
                        pass
        elif ev.get("type") == "result":
            result = ev
    return result


def _why(proc) -> str:
    """The last line the agent printed to stderr, so "exited with status 1" says why (a stale login, a refused host)."""
    lines = [ln.strip() for ln in (proc.stderr or "").splitlines() if ln.strip()]
    return f": {lines[-1][:200]}" if lines else ""


def parse_codex_result(proc) -> str:
    """`codex exec` writes progress to stderr and only the final message to stdout."""
    if proc.returncode != 0:
        raise SandboxError(f"Codex exited with status {proc.returncode}{_why(proc)}")
    if not (proc.stdout or "").strip():
        raise SandboxError("Codex returned no answer")
    return proc.stdout.strip()


def parse_result(proc) -> str:
    if proc.returncode != 0:
        try:  # with --output-format json the reason (e.g. "OAuth access token is invalid") is in stdout, not stderr
            out = json.loads(proc.stdout)
            why = f": {str(out.get('result') or out['subtype'])[:200]}"  # a budget stop has no result, only its subtype
        except (json.JSONDecodeError, KeyError, TypeError):
            why = _why(proc)
        raise SandboxError(f"Claude Code exited with status {proc.returncode}{why}")
    try:
        return json.loads(proc.stdout)["result"]
    except (json.JSONDecodeError, KeyError, TypeError):
        raise SandboxError("Claude Code returned output in an unexpected format") from None


class SandboxRunner:
    """An AgentRunner whose Claude Code process runs in the sandbox. `role` is triage, plan, implement, review or rework."""

    def __init__(self, role: str, *, image: str = IMAGE, execute=subprocess.run, sleep=time.sleep, env=None, which=shutil.which,
                 engine: containers.Engine | None = None, agent: str = "claude", model: str | None = None, popen=subprocess.Popen):  # fmt: skip
        if role not in ROLES:
            raise SandboxError(f"unknown sandbox role {role!r}")
        if agent not in AGENTS:
            raise SandboxError(f"unknown agent {agent!r}: one of {', '.join(AGENTS)}")
        if agent != "claude" and role in WRITABLE:
            raise SandboxError(f"{agent} is only allowed for read-only roles, not {role}")  # shortcut: Claude Code writes code
        self.role, self.image, self.env, self.agent, self.model = role, image, os.environ if env is None else env, agent, model
        self._exec, self._sleep, self._which, self._engine, self._popen = execute, sleep, which, engine, popen
        self.session_id = ""
        self.sessions: list[dict] = []  # one entry per finished call, read by pipeline._Audited for the audit log's cost

    def engine(self) -> containers.Engine:
        if self._engine is None:
            try:
                self._engine = containers.get_engine(
                    env=self.env, execute=self._exec, which=self._which, client_env=dict(self.env)
                )
            except containers.ContainerError as exc:
                raise SandboxError(str(exc)) from None
        return self._engine

    def _call(self, *args: str, timeout: int = 60, check: bool = True):
        try:
            return self.engine().call(*args, timeout=timeout, check=check)
        except containers.ContainerError as exc:
            raise SandboxError(str(exc)) from None

    def run(
        self,
        prompt,
        *,
        allowed_tools,
        timeout_s,
        max_cost_usd,
        cwd,
        sessions: Path | None = None,
        resume: str = "",
        on_step=None,
        uploads: Path | None = None,
    ):
        """`sessions`: a folder kept between runs (chat only) and `resume`: the session id to continue there. The id of the session
        that ran is left in `self.session_id`. `on_step`: called with one line per tool call while Claude Code works (Claude only)."""
        workspace, home = Path(cwd).resolve(), Path.home().resolve()
        if not workspace.is_dir() or workspace == home or workspace in home.parents:
            raise SandboxError("the workspace must be the task worktree, not the home directory or a parent of it")
        eng = self.engine()
        if not eng.installed():
            raise SandboxError(f"{eng.name} is not installed on the runner")
        login = None
        if self.agent == "codex":
            cred, login = None, codex_login(self.env)
            if not login:
                raise SandboxError("no Codex sign-in: run `codex login` (API keys are not used)")
        else:
            cred = credential(self.env, self.agent)
        rid = uuid.uuid4().hex[:10]
        net, proxy, box = f"kiln-{rid}", f"kiln-proxy-{rid}", f"kiln-run-{rid}"
        logs = log_dir(self.env)
        logs.mkdir(parents=True, exist_ok=True)
        blocked_log = logs / "blocked.log"
        before = blocked_log.stat().st_size if blocked_log.exists() else 0
        auth_copy = None
        try:
            if login:
                auth_copy = Path(tempfile.mkdtemp(prefix="kiln-codex-"))
                shutil.copy(login, auth_copy / "auth.json")
                (auth_copy / "auth.json").chmod(0o600)
            self._call(*eng.network_create_args(net))  # the sandbox reaches the proxy by IP: its network has no route out
            try:
                eng.start_detached(proxy_argv(eng, proxy, net, logs, self.role, self.image, self.agent))
            except containers.ContainerError as exc:
                raise SandboxError(str(exc)) from None
            self._wait_for_proxy(proxy)
            cmd = (
                claude_command(prompt, allowed_tools, max_cost_usd, self.model, resume if sessions else "", bool(on_step))
                if self.agent == "claude"
                else codex_command(prompt, allowed_tools, max_cost_usd, self.model)
            )
            if sessions:
                Path(sessions).mkdir(parents=True, exist_ok=True)
            argv = run_argv(
                eng,
                box,
                net,
                self.role,
                workspace,
                self._proxy_ip(proxy, net),
                cred,
                cmd,
                self.image,
                auth_copy,
                sessions,
                Path(uploads) if uploads else None,
            )
            try:
                proc = (
                    self._stream(argv, timeout_s, on_step)
                    if on_step and self.agent == "claude"
                    else self._exec(argv, capture_output=True, text=True, timeout=timeout_s, check=False, env=dict(self.env))
                )
            except subprocess.TimeoutExpired:
                raise SandboxError(f"timed out after {timeout_s}s") from None
            except OSError as exc:
                raise SandboxError(f"could not start {eng.name}: {exc.strerror}") from None
            if self.agent != "claude":
                return parse_codex_result(proc)
            return self._claude_result(proc)
        finally:
            if auth_copy:
                shutil.rmtree(auth_copy, ignore_errors=True)
            for cleanup in (("rm", "-f", box), ("rm", "-f", proxy), ("network", "rm", "-f", net)):
                try:
                    self._call(*cleanup, check=False)
                except SandboxError:
                    pass
            self._report_blocked(blocked_log, before)

    def _claude_result(self, proc) -> str:
        try:
            out = json.loads(proc.stdout)
            self.session_id = str(out.get("session_id", ""))
            # what the audit log charges this call (on a subscription, Claude Code's notional cost); a live run showed $0 without it
            u = out.get("usage") or {}
            u = (u.get("iterations") or [u])[-1]  # the last model call: the session's context now, not the run's total
            context = sum(int(u.get(k) or 0) for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
            self.sessions.append(
                {"session": self.session_id, "cost_usd": float(out.get("total_cost_usd") or 0), "context": context}
            )
        except (json.JSONDecodeError, AttributeError, TypeError, ValueError):
            self.session_id = ""
        return parse_result(proc)

    def _stream(self, argv, timeout_s, on_step, env=None, cwd=None) -> subprocess.CompletedProcess:
        """Run the agent and read its events as they come; returns what `subprocess.run` would, with the result event as stdout."""
        kw = {"cwd": cwd, "stdin": subprocess.DEVNULL} if cwd else {}  # host: never the parent's stdin (hostagent.py)
        proc = self._popen(
            argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=dict(self.env if env is None else env), **kw
        )
        err: list[str] = []
        reader = threading.Thread(target=lambda: err.append(proc.stderr.read()), daemon=True)  # stderr must not fill and block
        reader.start()
        fired: list[bool] = []
        timer = threading.Timer(timeout_s, lambda: (fired.append(True), proc.kill()))
        timer.start()
        try:
            result = stream_events(proc.stdout, on_step)
            proc.wait()
        finally:
            timer.cancel()
        reader.join(5)
        if fired:
            raise subprocess.TimeoutExpired(argv, timeout_s)
        return subprocess.CompletedProcess(argv, proc.returncode, json.dumps(result) if result else "", "".join(err))

    def _proxy_ip(self, proxy: str, net: str) -> str:
        fmt = '{{(index .NetworkSettings.Networks "%s").IPAddress}}' % net
        ip = (self._call("inspect", "-f", fmt, proxy).stdout or "").strip()
        if not ip:
            raise SandboxError("could not find the egress proxy's address")
        return ip

    def _wait_for_proxy(self, proxy: str) -> None:
        probe = f"import socket; socket.create_connection(('127.0.0.1', {PROXY_PORT}), 1)"
        for _ in range(20):
            if self._call("exec", proxy, "python3", "-c", probe, check=False).returncode == 0:
                return
            self._sleep(0.5)
        raise SandboxError("the egress proxy did not start")

    def _report_blocked(self, blocked_log: Path, before: int) -> None:
        try:
            with open(blocked_log, "rb") as f:
                f.seek(before)
                new = f.read().decode("utf-8", "replace").splitlines()
        except OSError:
            return
        if new:
            print(f"sandbox ({self.role}): the proxy blocked {len(new)} request(s); see {blocked_log}", file=sys.stderr)


def check(execute=subprocess.run, which=shutil.which, image: str = IMAGE, env=None) -> tuple[bool, str]:
    """(ok, detail): the engine is installed and answers, and the sandbox image has been built."""
    try:
        eng = containers.get_engine(env=env, execute=execute, which=which)
        have = eng.image_exists(image)
    except containers.ContainerError as exc:
        return False, str(exc)
    if not have:
        return False, f"image {image} is missing (run: kiln sandbox-build)"
    return True, f"docker running, image {image} present; refused requests are logged in {log_dir(env) / 'blocked.log'}"


def repo_image(repo: str | Path) -> str:
    """The sandbox image of one repo whose dependencies are baked in (`sandbox_requirements`)."""
    slug = re.sub(r"[^a-z0-9]+", "-", Path(repo).name.lower()).strip("-") or "repo"
    return f"kiln-sandbox-{slug}:latest"


def build_repo(
    repo: str | Path, requirements: tuple[str, ...], execute=subprocess.run, engine: containers.Engine | None = None
) -> int:
    """The base image plus this repo's own dependencies, installed while the image is built (the network is on for the build only;
    the sandbox that runs on it still has none). A live run found the implementer could not import the app it was fixing."""
    repo = Path(repo)
    try:
        eng = engine or containers.get_engine(execute=execute)
        with tempfile.TemporaryDirectory(prefix="kiln-sandbox-repo-") as ctx:
            names = sorted(
                {*requirements, *(p.name for p in repo.glob("requirements*.txt"))}
            )  # `-r other.txt` needs its neighbours
            for n in names:
                if not (repo / n).is_file() or "/" in n or n.startswith("."):
                    raise SandboxError(f"{repo / n} is not a requirements file at the top of the repo")
                shutil.copy(repo / n, Path(ctx) / n)
            installs = " ".join(f"-r /tmp/req/{n}" for n in requirements)
            (Path(ctx) / "Containerfile").write_text(
                f"FROM {IMAGE}\nUSER root\nRUN apt-get update && apt-get install -y --no-install-recommends python3-pip "
                f"&& rm -rf /var/lib/apt/lists/*\nCOPY {' '.join(names)} /tmp/req/\n"
                f"RUN python3 -m pip install --no-cache-dir --break-system-packages {installs} && rm -rf /tmp/req\n"
            )
            return eng.build(ctx, repo_image(repo), Path(ctx) / "Containerfile")
    except containers.ContainerError as exc:
        raise SandboxError(str(exc)) from None


def build(execute=subprocess.run, image: str = IMAGE, engine: containers.Engine | None = None) -> int:
    try:
        eng = engine or containers.get_engine(execute=execute)
        with tempfile.TemporaryDirectory(prefix="kiln-sandbox-build-") as ctx:
            shutil.copy(CONTAINERFILE, Path(ctx) / "Containerfile")
            shutil.copy(PROXY_SOURCE, Path(ctx) / "egress_proxy.py")
            return eng.build(ctx, image, Path(ctx) / "Containerfile")
    except containers.ContainerError as exc:
        raise SandboxError(str(exc)) from None
