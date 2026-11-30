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
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

from ..agents import AgentError
from . import containers

IMAGE = "factory-sandbox:latest"
ROLES = ("triage", "clarify", "plan", "implement", "review", "rework")
WRITABLE = ("implement", "rework")
PROXY_PORT = 3128
CREDENTIALS = ("ANTHROPIC_API_KEY", "CLAUDE_CODE_OAUTH_TOKEN")  # the first one that is set is the auth method in use
ALLOWED_HOSTS = ("api.anthropic.com:443",)  # start minimal: a missing endpoint shows up in blocked.log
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
    return Path(env.get("FACTORY_SANDBOX_LOG_DIR") or Path.home() / ".softwarefactory" / "sandbox")


def credential(env=None) -> str:
    env = os.environ if env is None else env
    for name in CREDENTIALS:
        if env.get(name):
            return name
    raise SandboxError("no Claude credential: set ANTHROPIC_API_KEY or CLAUDE_CODE_OAUTH_TOKEN")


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
        **QUIET_ENV,
    }


def proxy_argv(engine: containers.Engine, name: str, network: str, logs: Path, role: str, image: str = IMAGE) -> list[str]:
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
    for h in ALLOWED_HOSTS:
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
    cred: str,
    cmd: list[str],
    image: str = IMAGE,
) -> list[str]:
    """The `run` for the Claude container: exactly one mount, read-write only for the roles that write code."""
    return containers.run_argv(
        engine,
        containers.RunSpec(
            name=name,
            image=image,
            command=tuple(cmd),
            networks=(network,),
            mounts=(f"{workspace}:/workspace:{'rw' if role in WRITABLE else 'ro'}",),
            env=sandbox_env(f"http://{proxy_host}:{PROXY_PORT}"),
            env_names=(cred,),  # by name: the engine reads the value from its own environment, so it is never in argv
            tmpfs=TMPFS,
            workdir="/workspace",
            limits=containers.SANDBOX_LIMITS,
        ),
    )


def claude_command(prompt: str, allowed_tools, max_cost_usd: float) -> list[str]:
    return [
        "claude", "-p", prompt, "--output-format", "json", "--allowed-tools", ",".join(allowed_tools),
        "--permission-mode", "default", "--max-budget-usd", str(max_cost_usd),
    ]  # fmt: skip


def parse_result(proc) -> str:
    if proc.returncode != 0:
        raise SandboxError(f"Claude Code exited with status {proc.returncode}")
    try:
        return json.loads(proc.stdout)["result"]
    except (json.JSONDecodeError, KeyError, TypeError):
        raise SandboxError("Claude Code returned output in an unexpected format") from None


class SandboxRunner:
    """An AgentRunner whose Claude Code process runs in the sandbox. `role` is triage, plan, implement, review or rework."""

    def __init__(self, role: str, *, image: str = IMAGE, execute=subprocess.run, sleep=time.sleep, env=None, which=shutil.which,
                 engine: containers.Engine | None = None):  # fmt: skip
        if role not in ROLES:
            raise SandboxError(f"unknown sandbox role {role!r}")
        self.role, self.image, self.env = role, image, os.environ if env is None else env
        self._exec, self._sleep, self._which, self._engine = execute, sleep, which, engine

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

    def run(self, prompt, *, allowed_tools, timeout_s, max_cost_usd, cwd):
        workspace, home = Path(cwd).resolve(), Path.home().resolve()
        if not workspace.is_dir() or workspace == home or workspace in home.parents:
            raise SandboxError("the workspace must be the task worktree, not the home directory or a parent of it")
        eng = self.engine()
        if not eng.installed():
            raise SandboxError(f"{eng.name} is not installed on the runner")
        cred = credential(self.env)
        rid = uuid.uuid4().hex[:10]
        net, proxy, box = f"factory-{rid}", f"factory-proxy-{rid}", f"factory-run-{rid}"
        logs = log_dir(self.env)
        logs.mkdir(parents=True, exist_ok=True)
        blocked_log = logs / "blocked.log"
        before = blocked_log.stat().st_size if blocked_log.exists() else 0
        try:
            self._call(*eng.network_create_args(net))  # the sandbox reaches the proxy by IP: its network has no route out
            try:
                eng.start_detached(proxy_argv(eng, proxy, net, logs, self.role, self.image))
            except containers.ContainerError as exc:
                raise SandboxError(str(exc)) from None
            self._wait_for_proxy(proxy)
            argv = run_argv(eng, box, net, self.role, workspace, self._proxy_ip(proxy, net), cred,
                            claude_command(prompt, allowed_tools, max_cost_usd), self.image)  # fmt: skip
            try:
                proc = self._exec(argv, capture_output=True, text=True, timeout=timeout_s, check=False, env=dict(self.env))
            except subprocess.TimeoutExpired:
                raise SandboxError(f"timed out after {timeout_s}s") from None
            except OSError as exc:
                raise SandboxError(f"could not start {eng.name}: {exc.strerror}") from None
            return parse_result(proc)
        finally:
            for cleanup in (("rm", "-f", box), ("rm", "-f", proxy), ("network", "rm", "-f", net)):
                try:
                    self._call(*cleanup, check=False)
                except SandboxError:
                    pass
            self._report_blocked(blocked_log, before)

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
        return False, f"image {image} is missing (run: factory sandbox-build)"
    return True, f"docker running, image {image} present; refused requests are logged in {log_dir(env) / 'blocked.log'}"


def build(execute=subprocess.run, image: str = IMAGE, engine: containers.Engine | None = None) -> int:
    try:
        eng = engine or containers.get_engine(execute=execute)
        with tempfile.TemporaryDirectory(prefix="factory-sandbox-build-") as ctx:
            shutil.copy(CONTAINERFILE, Path(ctx) / "Containerfile")
            shutil.copy(PROXY_SOURCE, Path(ctx) / "egress_proxy.py")
            return eng.build(ctx, image, Path(ctx) / "Containerfile")
    except containers.ContainerError as exc:
        raise SandboxError(str(exc)) from None
