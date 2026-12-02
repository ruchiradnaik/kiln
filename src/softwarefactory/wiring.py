"""Production wiring: the real sandbox, GitHub, Google Chat and the schedule, assembled from factory.toml. Tests build their own pieces;
this is the only place that knows all of them."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

from . import config, engine, gchat, github, schedule
from . import twins as twinmod
from .audit import AuditLog
from .chat import ThreadNotifier
from .claims import ClaimTable
from .config import Config
from .github import GhPublisher, hostrun
from .knowledge import conventions_for
from .pipeline import Deps, Pipeline
from .service import Service
from .tasks import TaskStore
from .worktrees import Worktrees


def codeowners_of(repo: str | Path) -> list:
    for rel in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS"):
        f = Path(repo) / rel
        if f.is_file():
            return twinmod.parse_codeowners(f.read_text())
    return []


def build(cfg_path: str, env=None):
    """(cfg, service, adapter, pipeline_for, store) from the config file and the environment."""
    env = os.environ if env is None else env
    cfg = config.load(cfg_path)
    hooks = {}
    for space, var in cfg.gchat.get("webhooks", {}).items():
        if not env.get(var):
            raise config.ConfigError(f"[gchat.webhooks] {space}: the environment variable {var} is not set")
        hooks[space] = env[var]
    audit = AuditLog(cfg.state_dir / "audit.jsonl")
    store = TaskStore(cfg.state_dir / "tasks", audit)
    adapter = gchat.GChatAdapter(hooks, cfg.state_dir / "threads")
    pipelines: dict[str, Pipeline] = {}

    def pipeline_for(name: str) -> Pipeline:
        name = name or next(iter(cfg.registry()))
        if name not in pipelines:
            c = cfg.for_repo(name)
            pipelines[name] = Pipeline(
                Deps(
                    cfg=c,
                    store=store,
                    audit=audit,
                    claims=ClaimTable(cfg.state_dir / f"claims-{name}.json"),  # a path is only unique within one repo
                    worktrees=Worktrees(c.repo, cfg.state_dir / "wt" / name),
                    agents=lambda role, c=c: engine.sandboxed_runner(role, c),
                    notify=ThreadNotifier(adapter),
                    publisher=GhPublisher(hostrun, c.base_branch),
                    run=hostrun,
                    conventions=lambda files, c=c: conventions_for(c.repo, files),
                )
            )
        return pipelines[name]

    twin_store = twinmod.TwinStore(cfg.state_dir / "twins")
    service = Service(
        cfg, adapter, pipeline_for, store, audit, twin_store,
        lambda: engine.sandboxed_runner("twin", cfg),
        lambda repo, dev: twinmod.build_profile(repo, dev, codeowners_of(repo)),
    )  # fmt: skip
    return cfg, service, adapter, pipeline_for, store


def tick(cfg: Config, store: TaskStore, audit: AuditLog, pipeline_for, now=time.time, run=hostrun) -> list[str]:
    """Everything that happens without a person: watch open PRs, start scheduled tasks that are due."""
    out = github.watch_once(store, pipeline_for, run)
    for s in schedule.due(cfg.schedules, store.all(), now()):
        ev = schedule.retro_evidence(store.all(), audit) if s.name == "retro" else ""
        trig = schedule.trigger_for(s, now(), ev)
        space = cfg.gchat.get("ops_space", "")
        trig = type(trig)(trig.source, trig.key, trig.text, trig.actor, f"{space}/sched-{s.name}" if space else "", trig.repo)
        pipeline_for(s.repo).start(trig)
        out.append(f"started schedule {s.name}")
    return out


def serve(cfg_path: str, poll_s: int = 60) -> int:
    cfg, service, adapter, pipeline_for, store = build(cfg_path)
    g = cfg.gchat
    if not g.get("audience"):
        raise config.ConfigError(
            "[gchat] audience (the Google Cloud project number of the Chat app) is required to verify requests"
        )
    jwks = gchat.Jwks(g.get("jwks_url", gchat.CHAT_JWKS))
    verify = jwks.verifier(audience=str(g["audience"]), issuer=g.get("issuer", gchat.CHAT_ISSUER), email=g.get("email", ""))
    server = gchat.serve(service.handle, verify, adapter, int(g.get("port", 8080)), g.get("host", "127.0.0.1"))
    audit = AuditLog(cfg.state_dir / "audit.jsonl")

    def loop():
        while True:
            time.sleep(poll_s)
            server.pool.submit(
                lambda: tick(cfg, store, audit, pipeline_for)
            )  # the one worker: nothing else writes state meanwhile

    threading.Thread(target=loop, daemon=True).start()
    print(f"factory: listening on {server.server_address[0]}:{server.server_address[1]}/chat", flush=True)
    server.serve_forever()
    return 0
