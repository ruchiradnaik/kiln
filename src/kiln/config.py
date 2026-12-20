"""Kiln settings, from `kiln.toml`. Everything here is set by the operator, never by an agent: scope limits, escalation rules and
the rework cap are read by code, and no skill or model output can change them (SAFETY.md rule 6)."""

from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field, replace
from pathlib import Path

HARD_MAX_ROUNDS = 5  # whatever the file says, a task never reworks more than this before a human steps in


class ConfigError(ValueError):
    pass


def state_dir_name(base: Path) -> str:
    """`.kiln-state` next to the config; an install from before the rename keeps its `.factory-state` (tasks, sign-ins, audit log)."""
    return ".factory-state" if (base / ".factory-state").exists() and not (base / ".kiln-state").exists() else ".kiln-state"


def default_config(env=None, cwd: Path | None = None, home: Path | None = None) -> str:
    """FACTORY_CONFIG if set; else `kiln.toml` in this folder, or a `factory.toml` from before the rename; else `~/.kiln/kiln.toml`,
    the one the installer and the Kiln app use (they start in no project folder)."""
    env = os.environ if env is None else env
    cwd, home = cwd or Path.cwd(), home or Path.home()
    if env.get("FACTORY_CONFIG"):
        return env["FACTORY_CONFIG"]
    for name in ("kiln.toml", "factory.toml"):
        if (cwd / name).exists():
            return str(cwd / name)
    return str(home / ".kiln" / "kiln.toml")


# The kinds of work a model is chosen for. build: the session that triages, plans, builds and reworks a task (Claude Code); chat: talking
# with a person, twins and reading threads (Claude Code); review: the blind review (Codex).
MODEL_KINDS = ("build", "chat", "review")
CHAT_ROLES = ("chat", "twin", "intake", "persona")


@dataclass(frozen=True)
class Scope:
    max_files: int = 15
    max_added_lines: int = 400


@dataclass(frozen=True)
class RepoCfg:
    """One repository Kiln may work on. `description` is what routing and the twins use to pick it."""

    path: Path
    base_branch: str = "main"
    description: str = ""
    test_command: tuple[str, ...] = ()
    external_checks: tuple[tuple[str, ...], ...] = ()
    sandbox_requirements: tuple[str, ...] = ()  # requirements files baked into this repo's own sandbox image (sandbox-build)


@dataclass(frozen=True)
class Schedule:
    """A recurring task (maintenance, the weekly retro): an ordinary trigger from Kiln, through the same gate."""

    name: str
    every_hours: float
    request: str
    repo: str = ""


@dataclass(frozen=True)
class LogSource:
    """One log file the watcher tails (logwatch.py). `threshold` failures of one shape within `window_s` open an incident on `repo`."""

    path: str
    repo: str = ""
    service: str = ""
    threshold: int = 3
    window_s: int = 300


@dataclass(frozen=True)
class Config:
    repo: Path
    state_dir: Path
    base_branch: str = "main"
    max_rework_rounds: int = 3  # N: open question in OPEN_QUESTIONS.md
    twin_rounds: int = 2  # a twin thread is capped, then it posts one proposal
    triage_min_confidence: float = 0.7
    triggerers: tuple[str, ...] = ()  # chat user ids allowed to say "@kiln build X"; empty: nobody (fail closed)
    scope: Scope = field(default_factory=Scope)
    extra_protected: tuple[str, ...] = ()  # globs ADDED to the built-in escalation rules (gate.py); built-ins cannot be removed
    external_checks: tuple[tuple[str, ...], ...] = ()  # argv run in the worktree, e.g. ("pre-commit", "run", "--all-files")
    test_command: tuple[
        str, ...
    ] = ()  # e.g. ("pytest", "-q"): when set, a bug fix must add tests that are red without it and green with it
    reviewer_agent: str = (
        "codex"  # Codex is the only reviewer: a different model family than Claude, which builds (OPEN_QUESTIONS Q5)
    )
    reviewer_model: str | None = None
    models: dict = field(
        default_factory=dict
    )  # [models] build / chat / review: which model does which kind of work ("" = the CLI's own)
    worktree_retention_days: int = (
        7  # a merged or closed task's worktree is removed after this long, and only if nothing is unsaved
    )
    agent_runtime: str = "host"  # host: own Claude Code and Codex (hostagent.py); sandbox: the container
    chat_platform: str = "gchat"
    vcs: str = "github"  # where PRs live: github (azure and bitbucket are planned, vcs.py)
    repos: dict[str, RepoCfg] = field(default_factory=dict)  # name -> repo; empty means just `repo`, named "default"
    spec_min_paths: int = 4  # a feature touching this many paths gets a one-page spec a person approves before planning
    schedules: tuple[Schedule, ...] = ()
    logs: tuple[LogSource, ...] = ()  # [[logs]]: what the self-healing watcher tails
    incidents_per_hour: int = 3  # at most this many incident tasks open per hour, whatever the logs say
    incident_cooldown_s: int = 3600  # the same incident opens again only after this long
    sandbox_requirements: tuple[str, ...] = ()  # set by for_repo: the repo's requirements files, so its sandbox can run its tests
    twins: tuple[str, ...] = ()  # people who consented to an always-on twin at setup (PLAN_TWIN.md phase 2)
    chat: dict = field(
        default_factory=dict
    )  # the table named by chat_platform: [gchat], [slack], [teams] or [local] (see platforms.py)

    def registry(self) -> dict[str, RepoCfg]:
        return self.repos or {"default": RepoCfg(self.repo, self.base_branch, "", self.test_command, self.external_checks)}

    def for_repo(self, name: str) -> Config:
        """This config pointed at one registered repo: its path, base branch and own commands. Safety settings are shared."""
        if not name:
            return self
        r = self.registry()[name]
        return replace(
            self, repo=r.path, base_branch=r.base_branch, test_command=r.test_command, external_checks=r.external_checks,
            sandbox_requirements=r.sandbox_requirements,
        )  # fmt: skip


def load(path: str | Path) -> Config:
    p = Path(path)
    if not p.exists():
        raise ConfigError(f"no settings at {p} yet: run `kiln setup` to make them (or pass -c <file>)")
    try:
        raw = tomllib.loads(p.read_text())
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise ConfigError(f"{p}: {exc}") from None
    if raw.get("chat_platform", "gchat") not in ("gchat", "slack", "teams", "local", "kiln"):
        raise ConfigError("chat_platform must be gchat, slack, teams, local or kiln")
    if raw.get("auto_merge"):
        raise ConfigError("auto_merge is never allowed: a human merges every PR")
    if "repo" not in raw and not raw.get("repos"):
        raise ConfigError(f"{p}: `repo` (path of the repository) or a [repos.<name>] table is required")
    rounds = int(raw.get("max_rework_rounds", 3))
    if not 0 <= rounds <= HARD_MAX_ROUNDS:
        raise ConfigError(f"max_rework_rounds must be 0..{HARD_MAX_ROUNDS}")
    base = p.parent
    repos = {
        n: RepoCfg(
            (base / r["path"]).resolve(),
            r.get("base_branch", "main"),
            r.get("description", ""),
            tuple(r.get("test_command", ())),
            tuple(tuple(c) for c in r.get("external_checks", ())),
            tuple(r.get("sandbox_requirements", ())),
        )
        for n, r in raw.get("repos", {}).items()
    }
    if raw.get("vcs", "github") not in ("github", "azure", "bitbucket"):
        raise ConfigError("vcs must be github, azure or bitbucket")
    for x in raw.get("logs", ()):
        if not x.get("path") or int(x.get("threshold", 3)) < 1:
            raise ConfigError("[[logs]] needs a path and a threshold of 1 or more")
        if x.get("repo") and x["repo"] not in raw.get("repos", {}):
            raise ConfigError(f"[[logs]] repo {x['repo']!r} is not a [repos.<name>]")
    agent = raw.get("reviewer_agent", "codex")
    if agent != "codex":
        raise ConfigError('reviewer_agent must be "codex": Codex is the only reviewer (sign in with `codex login`)')
    if set(raw.get("models", {})) - set(MODEL_KINDS):
        raise ConfigError(f"[models] takes only {', '.join(MODEL_KINDS)}")
    if raw.get("agent_runtime", "host") not in ("host", "sandbox"):
        raise ConfigError("agent_runtime must be host or sandbox")
    return Config(
        repo=(base / raw["repo"]).resolve() if "repo" in raw else next(iter(repos.values())).path,
        state_dir=(base / raw.get("state_dir", state_dir_name(base))).resolve(),
        base_branch=raw.get("base_branch", "main"),
        max_rework_rounds=rounds,
        twin_rounds=int(raw.get("twin_rounds", 2)),
        triage_min_confidence=float(raw.get("triage_min_confidence", 0.7)),
        triggerers=tuple(raw.get("triggerers", ())),
        scope=Scope(**raw.get("scope", {})),
        extra_protected=tuple(raw.get("extra_protected", ())),
        external_checks=tuple(tuple(c) for c in raw.get("external_checks", ())),
        test_command=tuple(raw.get("test_command", ())),
        reviewer_agent=agent,
        reviewer_model=raw.get("reviewer_model"),
        agent_runtime=raw.get("agent_runtime", "host"),
        worktree_retention_days=int(raw.get("worktree_retention_days", 7)),
        models={k: str(v) for k, v in raw.get("models", {}).items() if str(v).strip()},
        chat_platform=raw.get("chat_platform", "gchat"),
        vcs=raw.get("vcs", "github"),
        repos=repos,
        spec_min_paths=int(raw.get("spec_min_paths", 4)),
        schedules=tuple(Schedule(**x) for x in raw.get("schedule", ())),
        twins=tuple(raw.get("twins", ())),
        logs=tuple(LogSource(**{**x, "path": str((base / x["path"]).resolve())}) for x in raw.get("logs", ())),
        incidents_per_hour=int(raw.get("incidents", {}).get("max_per_hour", 3)),
        incident_cooldown_s=int(raw.get("incidents", {}).get("cooldown_s", 3600)),
        chat=raw.get(raw.get("chat_platform", "gchat"), {}),
    )
