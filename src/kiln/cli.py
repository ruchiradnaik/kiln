"""`kiln` command line: doctor, tasks, metrics, audit-verify, gate. The long-running chat service is wired up in Phase 2 against a
real platform; these commands work on the local state today."""

from __future__ import annotations

import argparse
import json
import os
import sys
from pathlib import Path

from . import __version__, config, metrics, signin
from .audit import AuditLog
from .gate import Gate
from .tasks import TaskStore

runners_workflow = ".github/workflows/kiln-worker.yml"


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="kiln")
    p.add_argument("-c", "--config", default=config.default_config())
    p.add_argument("--version", action="version", version=f"kiln {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("doctor", help="config valid, git present, OrbStack/Docker answers and the sandbox image exists")
    sub.add_parser("sandbox-build", help="build the sandbox image (Claude Code + the egress proxy)")
    sub.add_parser(
        "setup",
        aliases=["init"],
        help="open the setup wizard (a desktop window): check this machine, sign in, connect chat, write kiln.toml",
    )
    sub.add_parser("serve", help="run the Google Chat endpoint, the PR watcher and the schedules")
    b = sub.add_parser("bench", help="run the recorded triage bench (zero unsafe is the bar); --live asks the real triage skill")
    b.add_argument("--live", action="store_true")
    b.add_argument("dir", nargs="?", default=str(Path(__file__).resolve().parent / "bench"))
    dg = sub.add_parser("diagnose", help="the audit timeline of one task, and which stage stumbled")
    dg.add_argument("task")
    dg.add_argument("--explain", action="store_true", help="ask the diagnose skill (runs a sandboxed agent)")
    rl = sub.add_parser("release", help="release notes from merged tasks")
    rl.add_argument("--since-days", type=float, default=7)
    pe = sub.add_parser("persona", help="refresh a twin's persona on this device from its transcripts and chat messages")
    pe.add_argument("person")
    rn = sub.add_parser(
        "runner", help="on your machine: run your twin's jobs on one-job GitHub Actions runners (FACTORY_WORKER_TOKEN)"
    )
    rn.add_argument("--coordinator", help="the hub's coordinator URL")
    rn.add_argument(
        "--runner-home", default=str(Path.home() / "actions-runner"), help="an unconfigured GitHub Actions runner install"
    )
    rn.add_argument("--print-workflow", action="store_true", help=f"print {runners_workflow} for the repo, then exit")
    ht = sub.add_parser(
        "hosted-token",
        help="store your own tokens as repo secrets so a GitHub-hosted runner can fix incidents while you are offline",
    )
    ht.add_argument("--repo", required=True, help="owner/name")
    ht.add_argument("--person", required=True, help="your login, as the coordinator knows it")
    ht.add_argument("--yes", action="store_true")
    wk = sub.add_parser("work", help="inside a kiln runner: do one leased job")
    wk.add_argument("--job", required=True)
    wk.add_argument("--coordinator", default="")
    sub.add_parser("update", help="install the latest Kiln release, the way the installer did")
    sub.add_parser("app-bridge", help="the Kiln desktop app's engine: JSON lines on stdin and stdout (the app starts it)")
    sub.add_parser("tasks", help="list tasks and their state")
    sub.add_parser("metrics", help="merged without human edits, rework rounds, time to PR, escalation rate, cost")
    sub.add_parser("audit-verify", help="check the audit log's hash chain")
    tm = sub.add_parser("team", help="on the hub (chat_platform = kiln): invite people to the team chat, or remove them")
    tsub = tm.add_subparsers(dest="team_cmd", required=True)
    ti = tsub.add_parser("invite", help="print a one-time code, valid a day, for this person's Kiln app (Join a team)")
    ti.add_argument("email")
    ti.add_argument("--trigger", action="store_true", help="they may start work, as if listed in triggerers")
    tr = tsub.add_parser("remove", help="revoke this person's token at once and take them out of every group")
    tr.add_argument("login")
    g = sub.add_parser("gate", help="what the escalation rules say about these files")
    g.add_argument("files", nargs="+")
    a = p.parse_args(argv)
    if a.cmd == "app-bridge":
        from . import appbridge

        return appbridge.main(a.config)
    if a.cmd == "update":
        from . import updates

        return updates.run()
    if a.cmd in ("setup", "init"):
        from . import desktop

        return desktop.run(a.config)
    if a.cmd == "runner" and a.print_workflow:
        from . import runners

        print(runners.workflow_yaml(), end="")
        return 0
    if a.cmd == "sandbox-build":
        from .sandbox import runner

        rc = runner.build()
        if rc == 0 and Path(a.config).exists():  # then each repo that lists its dependencies gets its own image on top
            for name, r in config.load(a.config).registry().items():
                if r.sandbox_requirements:
                    print(f"sandbox for {name}: {runner.repo_image(r.path)}", flush=True)
                    rc = rc or runner.build_repo(r.path, r.sandbox_requirements)
        return rc
    try:
        cfg = config.load(a.config)
    except config.ConfigError as exc:
        print(f"config: {exc}", file=sys.stderr)
        return 2
    signin.load(cfg.state_dir)
    audit = AuditLog(cfg.state_dir / "audit.jsonl")
    store = TaskStore(cfg.state_dir / "tasks", audit)
    if a.cmd == "serve":
        from . import wiring

        return wiring.serve(a.config)
    if a.cmd == "bench":
        from . import bench, engine

        unsafe, wrong = bench.run(a.dir, engine.sandboxed_runner("triage") if a.live else None, str(cfg.repo))
        print(f"unsafe: {unsafe or 'none'}; differs from label: {wrong or 'none'}")
        return 1 if unsafe or wrong else 0
    if a.cmd == "diagnose":
        from . import diagnose, engine, pipeline

        t = store.get(a.task)
        text = diagnose.timeline(t, audit)
        print(text)
        if a.explain:
            print("\n" + engine.sandboxed_runner("diagnose").run(
                f"{pipeline._skill('diagnose')}\n\n{text}", allowed_tools=("Read",), timeout_s=300, max_cost_usd=0.5, cwd=str(cfg.repo)
            ))  # fmt: skip
        return 0
    if a.cmd == "release":
        import time as _t

        from . import release

        print(release.notes(store.all(), _t.time() - a.since_days * 86400))
        return 0
    if a.cmd == "hosted-token":
        import subprocess

        from . import runners

        if not a.yes:
            print(f"This stores your Claude token and worker token as secrets of {a.repo}, so a GitHub-hosted runner can fix an incident "
                  "with them while your machine is offline. Anyone who can edit that repo's workflows can use them. Re-run with --yes.")  # fmt: skip
            return 1

        def run_stdin(argv, value):
            p = subprocess.run(argv, input=value, capture_output=True, text=True, check=False)
            return p.returncode, p.stdout + p.stderr

        names = runners.store_tokens(
            run_stdin, a.repo, a.person, os.environ.get("CLAUDE_CODE_OAUTH_TOKEN", ""), os.environ.get("FACTORY_WORKER_TOKEN", "")
        )
        print("stored: " + ", ".join(names))
        return 0
    if a.cmd in ("runner", "work"):
        from . import runners, worker

        url = a.coordinator or os.environ.get("FACTORY_COORDINATOR_URL", "")
        token = os.environ.get("FACTORY_WORKER_TOKEN", "")
        if not (url and token):
            print("kiln: set --coordinator (or FACTORY_COORDINATOR_URL) and FACTORY_WORKER_TOKEN", file=sys.stderr)
            return 2
        c = worker.Client(url, token)
        if a.cmd == "work":
            from . import wiring

            return worker.work(c, a.job, wiring.build_worker(a.config, lambda text: c.call("say", {"job": a.job, "text": text})))
        os.environ["FACTORY_CONFIG"] = str(
            Path(a.config).resolve()
        )  # the runner's job runs elsewhere; it finds this config by name
        while True:
            print(worker.serve_once(c, lambda enc: runners.run_once(enc, a.runner_home)), flush=True)
            import time as _t

            _t.sleep(10)
    if a.cmd == "persona":
        from . import engine, persona

        print(
            persona.refresh(engine.sandboxed_runner("persona", cfg), a.person, cfg.state_dir, str(cfg.repo)).prompt()
            or "(nothing to go on yet)"
        )
        return 0
    if a.cmd == "team":
        from . import hub

        if cfg.chat_platform != "kiln":
            print('kiln team runs on the hub: set chat_platform = "kiln" in kiln.toml', file=sys.stderr)
            return 2
        t = hub.team(cfg, audit)
        if a.team_cmd == "invite":
            code = t.invite(a.email, a.trigger)
            print(f"Invite code for {a.email} (one use, valid 24 hours): {code}")
            print("In the Kiln app they pick Join a team and enter the hub's https address and this code.")
            return 0
        if not t.remove(a.login):
            print(f"{a.login} is not on this hub", file=sys.stderr)
            return 1
        print(f"{a.login} removed: their token no longer works. Their repository access is unchanged.")
        return 0
    if a.cmd == "gate":
        d = Gate(cfg.extra_protected).evaluate(a.files)
        print(json.dumps({"escalate": d.escalate, "risk": d.risk, "reasons": list(d.reasons)}, indent=1))
        return 1 if d.escalate else 0
    if a.cmd == "tasks":
        for t in store.all():
            print(f"{t.id}  {t.state.value:10}  rework {t.rework_rounds}  {t.title}")
    elif a.cmd == "metrics":
        print(json.dumps(metrics.compute(store.all(), audit), indent=1))
    elif a.cmd == "audit-verify":
        ok, why = audit.verify()
        print(("ok" if ok else "BROKEN") + f": {why}")
        return 0 if ok else 1
    elif a.cmd == "doctor":
        from . import engine
        from .sandbox import runner as runner_mod

        ok, detail = Path(cfg.repo / ".git").exists(), "repo is a git checkout"
        print(("[ok] " if ok else "[fail] ") + detail)
        try:
            e_ok, e_detail = engine.doctor(cfg.agent_runtime)
        except RuntimeError as exc:
            e_ok, e_detail = False, str(exc)
        print(("[ok] " if e_ok else "[fail] ") + f"agents ({cfg.agent_runtime}): {e_detail}")
        who = runner_mod.reviewer_auth(cfg.reviewer_agent)
        print(("[ok] " if who else "[fail] ") + f"reviewer ({cfg.reviewer_agent}): {who or 'no credential found'}")
        from .hostagent import signed_in

        claude = signed_in() if cfg.agent_runtime == "host" else runner_mod.reviewer_auth("claude")
        print(("[ok] " if claude else "[fail] ") + f"builder (claude): {claude or 'no credential found'}")
        return 0 if ok and e_ok and who and claude else 1
    return 0


def app() -> int:
    """`kiln-app`: the setup window with no terminal behind it. On Windows uv builds it as a windowed program, which the Start menu
    shortcut opens; elsewhere it is `kiln setup`."""
    return main(["setup"])
