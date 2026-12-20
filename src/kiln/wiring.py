"""Production wiring: the real sandbox, GitHub, the chosen chat platform and the schedule, assembled from kiln.toml. Tests build their own pieces;
this is the only place that knows all of them."""

from __future__ import annotations

import dataclasses
import os
import sys
import threading
import time
from pathlib import Path

from . import config, engine, github, hub, inbound, logwatch, persona, platforms, schedule, tunnel, updates, vcs
from . import twins as twinmod
from .actors import FACTORY
from .audit import AuditLog
from .chat import ThreadNotifier
from .claims import ClaimTable
from .config import Config
from .github import hostrun
from .knowledge import conventions_for
from .pipeline import Deps, Pipeline
from .service import Service
from .tasks import FINAL, State, TaskStore
from .triggers import parse_command
from .worktrees import Worktrees


def codeowners_of(repo: str | Path) -> list:
    for rel in ("CODEOWNERS", ".github/CODEOWNERS", "docs/CODEOWNERS"):
        f = Path(repo) / rel
        if f.is_file():
            return twinmod.parse_codeowners(f.read_text())
    return []


def make_pipelines(cfg: Config, store: TaskStore, audit: AuditLog, adapter):
    """`pipeline_for(repo name)`: one Pipeline per registered repo, posting through `adapter`."""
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
                    publisher=vcs.build(c, hostrun),
                    run=hostrun,
                    conventions=lambda files, c=c: conventions_for(c.repo, files),
                )
            )
        return pipelines[name]

    return pipeline_for


def build_worker(cfg_path: str, say):
    """A worker's pipelines (`kiln work`): no chat platform and no chat secrets on the machine; posts go through the coordinator,
    which only lets them into the job's own thread."""
    cfg = config.load(cfg_path)
    audit = AuditLog(cfg.state_dir / "audit.jsonl")

    class ViaCoordinator:
        platform = "coordinator"

        def post(self, channel, thread, text):
            say(text)

        def history(self, channel, thread):
            return []

    return make_pipelines(cfg, TaskStore(cfg.state_dir / "tasks", audit), audit, ViaCoordinator())


def build(cfg_path: str, env=None):
    """(cfg, service, platform, pipeline_for, store) from the config file and the environment."""
    env = os.environ if env is None else env
    cfg = config.load(cfg_path)
    vcs.build(cfg, hostrun)  # an unsupported vcs fails at start, not at the first PR
    platform = platforms.build(cfg, env)
    audit = AuditLog(cfg.state_dir / "audit.jsonl")
    store = TaskStore(cfg.state_dir / "tasks", audit)
    adapter = platform.adapter
    pipeline_for = make_pipelines(cfg, store, audit, adapter)

    twin_store = twinmod.TwinStore(cfg.state_dir / "twins")
    service = Service(
        cfg, adapter, pipeline_for, store, audit, twin_store,
        lambda: engine.sandboxed_runner("twin", cfg),
        lambda repo, dev: twinmod.build_profile(repo, dev, codeowners_of(repo)),
        intake_agent=lambda: engine.sandboxed_runner("intake", cfg),
    )  # fmt: skip
    return cfg, service, platform, pipeline_for, store


def refresh_personas(cfg: Config, agent=None) -> list[str]:
    """Every consenting twin's persona, from this device's transcripts and thread logs (persona.py). A failure skips that person."""
    out = []
    for p in twinmod.TwinStore(cfg.state_dir / "twins").all():
        try:
            persona.refresh(agent or engine.sandboxed_runner("persona", cfg), p.developer, cfg.state_dir, str(cfg.repo))
            out.append(f"persona refreshed: {p.developer}")
        except Exception as exc:  # noqa: BLE001 - one person's sources must not stop the others
            out.append(f"persona {p.developer}: {type(exc).__name__}")
    return out


def tick(
    cfg: Config,
    platform,
    store: TaskStore,
    audit: AuditLog,
    pipeline_for,
    now=time.time,
    run=hostrun,
    personas=refresh_personas,
    watch: logwatch.LogWatch | None = None,
) -> list[str]:
    """Everything that happens without a person: watch open PRs, start scheduled tasks that are due. The weekly retro also refreshes the
    twins' personas."""
    out = github.watch_once(store, pipeline_for, run, lambda repo: vcs.build(cfg, run))
    for t in store.all():  # a task parked on another task's files goes ahead once that task is merged or closed
        if t.state is State.PLANNED and t.parked:
            if pipeline_for(t.repo).resume_parked(t).state is not State.PLANNED:
                out.append(f"{t.id}: resumed")
    keep = cfg.worktree_retention_days * 86400
    for t in store.all():  # retention: a merged or closed task's worktree, once it is old enough and nothing in it is unsaved
        if t.state in (State.MERGED, State.CLOSED) and t.worktree and Path(t.worktree).is_dir() and now() - t.updated >= keep:
            if pipeline_for(t.repo).clean(t):
                out.append(f"{t.id}: worktree removed")
    for s in schedule.due(cfg.schedules, store.all(), now()):
        ev = schedule.retro_evidence(store.all(), audit) if s.name == "retro" else ""
        trig = schedule.trigger_for(s, now(), ev)
        trig = type(trig)(trig.source, trig.key, trig.text, trig.actor, platform.ops(s.name), trig.repo)
        pipeline_for(s.repo).start(trig)
        out.append(f"started schedule {s.name}")
        if s.name == "retro":
            out += personas(cfg)
    if watch is not None:  # self-healing: a failure shape over its threshold opens an incident task in the ops thread
        due, notes = watch.poll()
        out += notes
        for inc in due:
            audit.append("incident.opened", "-", FACTORY, key=inc.key, count=len(inc.records))
            pipeline_for(inc.source.repo).start(inc.trigger(platform.ops("incident"), inc.source.window_s))
            out.append(f"incident opened: {inc.key}")
    return out


def recover(store: TaskStore, pipeline_for) -> list[str]:
    """At start-up: every task Kiln was still working on when it stopped continues in its own session, or goes to a person."""
    return [f"{t.id}: {pipeline_for(t.repo).recover(t).state.value}" for t in store.all() if t.running and t.state not in FINAL]


def update_notice(platform, notice: updates.Notice, m=None) -> None:
    """A newer Kiln release, said once in chat: unasked in the ops thread when there is one (the local chat always has one), else to each
    person in the thread where they next talk to Kiln (`m`, a message just handled)."""
    ops = platform.ops("update")
    if m is None:
        if ops and (line := notice.for_person("#ops")):
            channel, _, thread = ops.partition("/")
            platform.adapter.post(channel, thread, line)
    elif not ops and not m.user_is_bot and parse_command(m.text) is not None and (line := notice.for_person(m.user)):
        platform.adapter.post(m.channel, m.thread, line)


def serve(cfg_path: str, poll_s: int = 60) -> int:
    cfg, service, platform, pipeline_for, store = build(cfg_path)
    notice = updates.Notice(cfg.state_dir / "update.json")

    team = hub.team(cfg, service.audit) if platform.name == "kiln" else None

    def handle(m):
        if team is not None:  # people the operator invited with --trigger may start work, as if listed in triggerers
            service.cfg = dataclasses.replace(cfg, triggerers=(*cfg.triggerers, *team.triggerers()))
        service.handle(m)
        update_notice(platform, notice, m)

    if platform.name in ("local", "kiln"):  # read people's messages from the chat tables the Kiln app (or the hub's API) writes
        platform.adapter.refile(
            lambda th: getattr(service._load(f"{platform.name}:{platform.name}:{th}"), "repo", "")
        )  # threads from before projects
        pool = inbound.LoudPool(max_workers=1)
        if team is not None:
            hub.operator_token(cfg, team)  # the operator's own Kiln app talks to this hub like everyone else's
            server = hub.serve(team, platform.port, platform.host)
            threading.Thread(target=server.serve_forever, daemon=True, name="hub").start()
            tunnel.start()
            print(f"kiln: team chat hub on {platform.host}:{server.server_address[1]}/c/", flush=True)
    else:
        server = inbound.serve(platform, handle)
        pool = server.pool
        tunnel.start()
    audit = AuditLog(cfg.state_dir / "audit.jsonl")
    watch = (
        logwatch.LogWatch(cfg.logs, cfg.state_dir / "logwatch.json", cfg.incidents_per_hour, cfg.incident_cooldown_s)
        if cfg.logs
        else None
    )

    def loop():
        while True:
            time.sleep(poll_s)
            pool.submit(
                lambda: tick(cfg, platform, store, audit, pipeline_for, watch=watch)
            )  # the one worker: nothing else writes state
            pool.submit(update_notice, platform, notice)

    pool.submit(recover, store, pipeline_for)  # first, before any new work
    threading.Thread(target=loop, daemon=True).start()
    if platform.name not in ("local", "kiln"):
        print(
            f"kiln: {platform.name} listening on {server.server_address[0]}:{server.server_address[1]}{platform.path}", flush=True
        )
        server.serve_forever()
        return 0
    if team is None:
        print("kiln: chat in the Kiln app (This computer)", flush=True)
    pool.submit(update_notice, platform, notice)
    while True:
        poll_local(platform.adapter, pool, handle)
        time.sleep(0.5)


def poll_local(adapter, pool, handle) -> int:
    """Hand each new message from the person to the one worker. Returns how many."""
    new = adapter.unhandled()
    for m in new:
        pool.submit(_safe, handle, m)
    return len(new)


def _safe(handle, m) -> None:
    try:
        handle(m)
    except Exception as exc:  # noqa: BLE001 - never kill the worker; the operator sees stderr
        print(f"kiln: handling a chat message failed: {type(exc).__name__}: {exc}", file=sys.stderr)
