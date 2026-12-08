"""The ONE container-engine abstraction: the Docker CLI, served by OrbStack on macOS (Docker Engine on Linux). Every container call
in Kiln goes through here (a repo test fails if a command is built anywhere else), so every role gets the same security flags,
the same limits and the same network model.

There is exactly one engine. podman is not supported (it was removed when the project moved to OrbStack): a `container_engine:
podman` in kiln.toml or FACTORY_CONTAINER_ENGINE=podman is an error that says so. `container_engine` may be `auto` (the default,
the same as `docker`) or `docker`; the setup wizard saves `docker` in kiln.toml and in the runner's .env.

OrbStack specifics (everything else is plain Docker):
  * `orb start` starts it (macOS); the Docker CLI talks to it through the `orbstack` docker context, which OrbStack selects itself.
  * user mapping: the sandbox runs as `--user <uid>:<gid>` so the workspace bind mount stays writable by the runner's user. Rootless
    Docker (Linux) maps container root to the runner's user already, so it gets no `--user`.
  * `docker run` joins one network; the egress proxy needs three. It is created on the first, connected to the others, then started
    (`start_detached`).
  * the network with a route out is `bridge`; `network create --internal` makes the sandbox network (no route out).
  * compose: `docker compose` (the v2 plugin OrbStack ships) or the standalone `docker-compose`.
Mount flags (`:ro` / `:rw`) are the same everywhere; no SELinux relabel flag (`:z`) is used.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

DOCKER = "docker"
ENGINES = (DOCKER,)
CHOICES = ("auto", DOCKER)
ENGINE_ENV = "FACTORY_CONTAINER_ENGINE"  # in the runner's .env (written by the operator) and honoured by every factory process
CONFIG_KEY = "container_engine"  # in kiln.toml
ORBSTACK_URL = "https://orbstack.dev"
DOCKER_ENGINE_URL = "https://docs.docker.com/engine/install/"
WSL_DOCKER_HINT = (
    "Docker is not available inside WSL. Install Docker Engine in this distro (https://docs.docker.com/engine/install/), or turn on "
    "your Windows Docker integration for this distro"
)

# What the engine CLIENT may see. Nothing here reaches a container: a container's environment is only what its role names.
CLIENT_ENV = (
    "PATH",
    "HOME",
    "TMPDIR",
    "USER",
    "XDG_RUNTIME_DIR",
    "XDG_CONFIG_HOME",
    "XDG_DATA_HOME",
    "CONTAINER_HOST",
    "CONTAINER_CONNECTION",
    "DOCKER_HOST",
    "DOCKER_CONTEXT",
    "DOCKER_CONFIG",
    "DOCKER_CERT_PATH",
    "DOCKER_TLS_VERIFY",
)


# The resource limits of each role, one definition for both engines. None = the engine's default (no flag).
@dataclass(frozen=True)
class Limits:
    pids: int | None = None
    memory: str | None = None
    cpus: str | None = None

    def args(self) -> list[str]:
        out = []
        if self.cpus:
            out.append(f"--cpus={self.cpus}")
        if self.memory:
            out.append(f"--memory={self.memory}")
        if self.pids:
            out.append(f"--pids-limit={self.pids}")
        return out


NO_LIMITS = Limits()
SANDBOX_LIMITS = Limits(pids=512)  # the Claude container (plan / implement / reviewer)
GUARD_LIMITS = Limits(pids=1024, memory="4g")  # the guardrail commands (pytest, schemathesis, ...)


class ContainerError(RuntimeError):
    """An engine call failed, or the engine cannot be used. The message says what to do."""


@dataclass
class RunSpec:
    """Everything one `run` needs. `run_argv` is the only place that turns it into flags, for either engine."""

    name: str
    image: str
    command: tuple[str, ...] = ()
    networks: tuple[str, ...] = ()
    mounts: tuple[str, ...] = ()  # host:container:mode
    env: dict = field(default_factory=dict)  # NAME -> value (fixed values only)
    env_names: tuple[str, ...] = ()  # passed by name: the engine reads the value from its own environment, never from argv
    tmpfs: tuple[str, ...] = ()
    workdir: str | None = None
    limits: Limits = NO_LIMITS
    detach: bool = False
    user: str = "mapped"  # mapped: the runner's user (keep-id / --user) | proxy: mapped on Docker only
    cap_drop: str = "ALL"


def run_argv(engine: "Engine", spec: RunSpec) -> list[str]:
    """`docker run ...` with the security flags every role gets: no new privileges, all capabilities dropped, read-only root,
    nothing pulled, removed on exit."""
    argv = [engine.name, "run"]
    if spec.detach:
        argv.append("--detach")
    argv += ["--rm", "--pull=never", "--name", spec.name]
    for n in spec.networks:
        argv += ["--network", n]
    argv += engine.user_args(spec.user)
    argv += [f"--cap-drop={spec.cap_drop}", "--security-opt", "no-new-privileges", *spec.limits.args(), "--read-only"]
    for t in spec.tmpfs:
        argv += ["--tmpfs", t]
    for m in spec.mounts:
        argv += ["-v", m]
    if spec.workdir:
        argv += ["--workdir", spec.workdir]
    for k, v in spec.env.items():
        argv += ["-e", f"{k}={v}"]
    for k in spec.env_names:
        argv += ["-e", k]
    return [*argv, spec.image, *spec.command]


class Engine:
    """The Docker engine (OrbStack on macOS) with an injectable `execute` (subprocess.run) and `which`, so tests record argv instead
    of running anything. `env` is what the engine CLI gets as its environment (None: inherit)."""

    def __init__(
        self,
        name: str = DOCKER,
        *,
        execute=subprocess.run,
        which=shutil.which,
        env: dict | None = None,
        uid: int | None = None,
        gid: int | None = None,
        rootless: bool | None = None,
    ):
        if name != DOCKER:
            raise ContainerError(unsupported_engine(name))
        self.name, self._exec, self._which, self.env = name, execute, which, env
        self._uid = os.getuid() if uid is None and hasattr(os, "getuid") else uid
        self._gid = os.getgid() if gid is None and hasattr(os, "getgid") else gid
        self._rootless = rootless
        self._compose: list[str] | None = None

    # ---- running the CLI
    def installed(self) -> bool:
        return self._which(self.name) is not None

    def call(self, *args: str, timeout: int = 60, check: bool = False, **kw) -> subprocess.CompletedProcess:
        """Run `docker <args>`, capturing output. A command that cannot run (missing, timed out) is a ContainerError; a non-zero
        exit is returned, or raised with `check=True`."""
        try:
            p = self._exec([self.name, *args], capture_output=True, text=True, timeout=timeout, check=False, env=self.env, **kw)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ContainerError(f"{self.name} {args[0] if args else ''} failed to run: {type(exc).__name__}") from None
        if check and p.returncode != 0:
            raise ContainerError(f"{self.name} {args[0]} failed: {(p.stderr or '').strip()[-200:]}")
        return p

    def argv(self, *args: str) -> list[str]:
        return [self.name, *args]

    # ---- state
    def running(self) -> bool:
        """Does the engine answer? The SERVER version is asked for, since the Docker client alone always answers."""
        try:
            return self.call(*self.running_args(), timeout=30).returncode == 0
        except ContainerError:
            return False

    def running_args(self) -> list[str]:
        return ["version", "--format", "{{.Server.Version}}"]

    def version(self) -> str:
        try:
            p = self.call("--version", timeout=15)
        except ContainerError:
            return ""
        m = re.search(r"(\d+\.\d+(?:\.\d+)?)", p.stdout or "")
        return m.group(1) if p.returncode == 0 and m else ""

    @property
    def rootless(self) -> bool:
        """Rootless Docker (the daemon runs as the runner's user). OrbStack is not rootless: it gets `--user`."""
        if self._rootless is None:
            self._rootless = False
            try:
                p = self.call("info", "--format", "{{json .SecurityOptions}}", timeout=30)
                self._rootless = p.returncode == 0 and "rootless" in (p.stdout or "")
            except ContainerError:
                pass
        return self._rootless

    # ---- the flags
    def user_args(self, role: str = "mapped") -> list[str]:
        """Run as the runner's own user, not root, so the workspace stays writable by it."""
        if self.rootless or self._uid is None:
            return []
        return ["--user", f"{self._uid}:{self._gid if self._gid is not None else self._uid}"]

    @property
    def default_network(self) -> str:
        """The network with a route out, which only the proxy joins."""
        return "bridge"

    def image_exists_args(self, image: str) -> list[str]:
        return ["image", "inspect", image]

    def network_exists_args(self, network: str) -> list[str]:
        return ["network", "inspect", network]

    def network_create_args(self, network: str) -> list[str]:
        """A throw-away internal network: no route out."""
        return ["network", "create", "--internal", network]

    def image_exists(self, image: str) -> bool:
        return self.call(*self.image_exists_args(image), timeout=30).returncode == 0

    def network_exists(self, network: str) -> bool:
        return self.call(*self.network_exists_args(network), timeout=30).returncode == 0

    def start_detached(self, argv: list[str], timeout: int = 60) -> None:
        """Run a detached container built by `run_argv`. `docker run` takes one network, so on several: create it on the first,
        connect the rest, start it."""
        if argv.count("--network") <= 1:
            self.call(*argv[1:], timeout=timeout, check=True)
            return
        for step in docker_detached_steps(argv):
            self.call(*step, timeout=timeout, check=True)

    # ---- images
    def build_args(self, context: str | Path, tag: str, containerfile: str | Path, build_args: dict | None = None) -> list[str]:
        """`build -t tag -f Containerfile context`: no engine-specific flag (BuildKit is the default)."""
        out = ["build"]
        for k, v in (build_args or {}).items():
            out += ["--build-arg", f"{k}={v}"]
        return [*out, "-t", tag, "-f", str(containerfile), str(context)]

    def build(self, context, tag, containerfile, build_args=None, timeout: int = 1800) -> int:
        """Build with the CLI attached to the terminal (progress is shown); returns the exit code."""
        try:
            kw = {"env": self.env} if self.env is not None else {}
            return self._exec(
                [self.name, *self.build_args(context, tag, containerfile, build_args)], check=False, **kw
            ).returncode
        except OSError as exc:
            raise ContainerError(f"could not start {self.name}: {exc.strerror}") from None

    # ---- compose
    def compose_label(self) -> str:
        return f"{self.name} compose"

    def compose_base(self) -> list[str]:
        """The compose command that works here: `docker compose`, else the standalone `docker-compose`."""
        if self._compose is None:
            for base in ([self.name, "compose"], ["docker-compose"]):
                if self._which(base[0]) is None:
                    continue
                try:
                    p = self._exec([*base, "version"], capture_output=True, text=True, timeout=30, check=False, env=self.env)
                except (OSError, subprocess.TimeoutExpired):
                    continue
                if p.returncode == 0:
                    self._compose = base
                    break
            else:
                raise ContainerError(
                    "no compose provider found: OrbStack ships `docker compose`; or install the Docker Compose plugin"
                )
        return list(self._compose)

    def compose_argv(self, project: str | None, files: list[str | Path], *args: str) -> list[str]:
        """`<compose> [-p project] -f file ... <args>`. Run `down` and `up` the same way."""
        out = self.compose_base()
        if project:
            out += ["-p", project]
        for f in files:
            out += ["-f", str(f)]
        return [*out, *args]


def docker_detached_steps(argv: list[str]) -> list[list[str]]:
    """The calls (without the engine name) that start `docker run --detach ... --network a --network b ...` on several networks."""
    rest, nets, i = [], [], 1
    while i < len(argv):
        a = argv[i]
        if a == "--network":
            nets.append(argv[i + 1])
            i += 2
            continue
        if a != "--detach":
            rest.append(a)
        i += 1
    name = rest[rest.index("--name") + 1]
    create = ["create", *rest[1:]]  # rest[0] is `run`
    at = create.index("--name") + 2
    create[at:at] = ["--network", nets[0]]
    return [create, *[["network", "connect", n, name] for n in nets[1:]], ["start", name]]


# ---- choosing the engine ---------------------------------------------------------------------------------------------------


def unsupported_engine(value: str) -> str:
    if (value or "").strip().lower() == "podman":
        return (
            "podman is no longer supported: Kiln uses OrbStack (the Docker CLI). Remove container_engine: podman, install OrbStack from "
            + ORBSTACK_URL
        )
    return f"unknown container engine {value!r}: the only engine is docker (OrbStack on macOS); use auto or docker"


def validate(value: str, source: str) -> str:
    v = (value or "auto").strip().lower()
    if v not in CHOICES:
        raise ContainerError(f"{source}: {unsupported_engine(value)}")
    return v


DOCKER_DESKTOP_WINDOWS_URL = "https://docs.docker.com/desktop/setup/install/windows-install/"


def requested_engine(env=None, config_dir: str | Path | None = None) -> str:
    """What the process was asked to use: env FACTORY_CONTAINER_ENGINE, else auto."""
    env = os.environ if env is None else env
    if v := (env.get(ENGINE_ENV) or "").strip():
        return validate(v, ENGINE_ENV)
    return "auto"


def os_name() -> str:
    return {"darwin": "macos", "win32": "windows"}.get(sys.platform, "linux")


def start_hint(name: str, os_label: str) -> str:
    """How to start a stopped engine on this OS."""
    if os_label == "macos":
        return "orb start (or open the OrbStack app and wait until it is running)"
    if os_label == "wsl":
        return "`sudo systemctl start docker` if Docker runs inside WSL, or start your Windows Docker integration"
    if os_label == "windows":
        return "open Docker Desktop and wait until it says Engine running"
    return "sudo systemctl start docker"


def install_hint(name: str, os_label: str) -> str:
    if os_label == "macos":
        return f"install OrbStack: brew install orbstack (or {ORBSTACK_URL})"
    if os_label == "wsl":
        return WSL_DOCKER_HINT
    if os_label == "windows":
        return f"install Docker Desktop (WSL 2 backend): {DOCKER_DESKTOP_WINDOWS_URL}"
    return f"install Docker Engine: {DOCKER_ENGINE_URL}"


def engine_status(
    *, which=shutil.which, execute=subprocess.run, os_label: str | None = None, env=None, names=ENGINES
) -> list[dict]:
    """One dict (the one engine), as a list for the wizard, doctor and the setup UI: {name, installed, running, version, startable,
    how_to_start, install_hint}. `startable`: Kiln can start it itself (`orb start` on macOS) once the user agrees."""
    os_label = os_label or os_name()
    e = Engine(DOCKER, execute=execute, which=which, env=env)
    installed = e.installed()
    running = installed and e.running()
    return [
        {
            "name": DOCKER,
            "installed": installed,
            "running": bool(running),
            "version": e.version() if installed else "",
            "startable": bool(installed and not running and os_label == "macos" and which("orb") is not None),
            "how_to_start": "" if running or not installed else start_hint(DOCKER, os_label),
            "install_hint": "" if installed else install_hint(DOCKER, os_label),
        }
    ]


@dataclass
class Choice:
    engine: str | None  # None: not installed
    requested: str
    installed: bool
    running: bool
    reason: str


def choose(requested: str, statuses: list[dict]) -> Choice:
    """The engine is always docker; report whether it is installed and running."""
    validate(requested, "container engine")
    s = next((x for x in statuses if x["name"] == DOCKER), {})
    if not s.get("installed"):
        return Choice(None, requested, False, False, "Docker (OrbStack) is not installed")
    if not s.get("running"):
        return Choice(DOCKER, requested, True, False, "Docker (OrbStack) is installed but not running")
    return Choice(DOCKER, requested, True, True, "Docker (OrbStack) is installed and running")


def get_engine(
    requested: str | None = None,
    *,
    env=None,
    config_dir: str | Path | None = None,
    execute=subprocess.run,
    which=shutil.which,
    client_env: dict | None = None,
) -> Engine:
    """The Engine for this process. Raises a ContainerError that says what to do when it is missing or stopped."""
    req = validate(requested, "container engine") if requested else requested_engine(env, config_dir)
    if req == DOCKER:  # named explicitly: used without probing
        return Engine(DOCKER, execute=execute, which=which, env=client_env)
    statuses = engine_status(which=which, execute=execute, env=client_env)
    choice = choose(req, statuses)
    if choice.engine is None:
        raise ContainerError(f"Docker is not installed: {statuses[0]['install_hint']}")
    if not choice.running:
        raise ContainerError(f"Docker is installed but not running: {statuses[0]['how_to_start']}")
    return Engine(DOCKER, execute=execute, which=which, env=client_env)


# ---- installing OrbStack (macOS only, only after an explicit yes) -----------------------------------------------------------


def install_orbstack_plan(os_label: str, which=shutil.which) -> dict:
    """{display: [[argv]...], commands: [[argv]...] | None, note}. Only macOS with Homebrew can be done by Kiln."""
    cmds = [["brew", "install", "orbstack"], ["orb", "start"]]
    if os_label == "macos":
        if which("brew") is None:
            return {"display": cmds, "commands": None, "note": "Homebrew is not installed: get it from https://brew.sh first"}
        return {"display": cmds, "commands": cmds, "note": ""}
    return {"display": [], "commands": None, "note": install_hint(DOCKER, os_label)}


def wait_until(predicate, *, timeout_s: float, interval_s: float, sleep=time.sleep, monotonic=time.monotonic) -> bool:
    """Poll `predicate` until it is true or `timeout_s` passes."""
    start = monotonic()
    while True:
        if predicate():
            return True
        if monotonic() - start >= timeout_s:
            return False
        sleep(interval_s)
