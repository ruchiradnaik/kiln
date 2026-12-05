# Software factory

A software factory that lives in the team's chat. Humans decide what to build in Google Chat, Slack or Microsoft Teams (chosen in `factory.toml`); agents plan, build, test
and review it; **a human merging the PR is the only way code reaches `main`.** Self-hosted, on the team's own Claude subscription,
sandboxed in Docker (OrbStack on macOS). The plan: *Software Factory: Plan* (Nov 2026). The rules: [SAFETY.md](SAFETY.md). What is
undecided: [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md).

```
chat  @factory build X ─▶ triage skill ─▶ hard gate (code) ─▶ plan ─▶ claim files ─▶ worktree + fresh session
   ▲                                          │ escalate                                   │ implement
   │ plan, progress, escalations,             ▼                                            ▼
   │ merge brief (one thread per task)     a person ◀── cap reached ── rework ◀── checks (code) ─▶ blind reviewer
   └──────────────────────────────────────────────────────────────────── draft PR ─▶ CI ─▶ ready ─▶ a person merges
```

## Layout

| Module | Plan component |
|---|---|
| `triggers.py`, `chat.py` | Chat adapters, the explicit trigger (`@factory build X`, or a reaction on a proposal); the log watcher is `incident_trigger` |
| `pipeline.py` | Orchestrator: runs the stages (clarify, spec, decompose, plan, build, review), audits each one |
| `service.py`, `repos.py` | The conversation: plain words go straight to Claude Code (one sandboxed worktree per conversation, a PR through the same gate and review on ask); `build` requests, which repo, the twin's discussion and the person's `go`, answers that resume a task |
| `inbound.py`, `platforms.py` | The one inbound server and the platform picked by `chat_platform` |
| `gchat.py`, `slack.py`, `teams.py` | The three chat connectors: verified inbound requests, thread-true posts, thread log |
| `github.py` | The draft-PR publisher (`gh`) and the watcher: CI, human pushes, merge and close |
| `schedule.py`, `release.py`, `diagnose.py`, `bench.py` | Scheduled upkeep and the weekly retro, release notes, the audit timeline of a task, the triage bench |
| `desktop.py`, `setup_ui/`, `wizard.py` | `factory setup`: the desktop setup wizard (machine checks, sign-in, repos, chat), and the `factory.toml` it writes |
| `wiring.py` | The production assembly (`factory serve`): sandbox, GitHub, the chat platform, schedules |
| `tasks.py`, `claims.py`, `worktrees.py` | Task state machine, file-level claims, one git worktree per task |
| `skills/*/SKILL.md` (in the package) | Skills per stage: triage, clarify, spec, decompose, plan, implement (+ debug, verify, incident, maintain), review, rework, twin, retro, diagnose, and the `using-factory` index. See [SKILLS.md](SKILLS.md) |
| `triage.py`, `gate.py` | Triage verdict (with the prompt-injection and out-of-scope question) and the deterministic hard escalation rules |
| `checks.py` | Checks stage: test tampering, scope limits, secret/pattern/dependency scans, red-to-green, the repo's own commands |
| `review.py` | Blind reviewer (diff + evidence + conventions only) and the rework protocol |
| `merge_brief.py` | Risk, what changed, the PR split in reading order |
| `twins.py`, `knowledge.py` | Twin profiles (consent, CODEOWNERS, git history), capped debate; per-folder conventions |
| `audit.py`, `metrics.py` | Hash-chained audit log; merged without human edits, rework rounds, time to PR, escalation rate, cost |
| `sandbox/`, `engine.py` | The engine: Claude Code in a network-isolated Docker container (OrbStack), allowlisted egress proxy, no secrets |

## Run it

Installing it as a user: see [INSTALL.md](INSTALL.md) (`pip install`, `factory setup` desktop wizard, the chat app). From a clone:

```bash
python3 -m venv .venv && .venv/bin/pip install -r factory/requirements-dev.txt -e factory
.venv/bin/python -m pytest -q factory/tests       # real git repo, scripted agents, fake container engine: no model, no network
orb start && .venv/bin/factory sandbox-build      # once: the sandbox image (Claude Code + the egress proxy)
.venv/bin/factory -c factory.toml doctor
```

`factory.toml`: see [factory.example.toml](factory.example.toml). `repo` or `[repos.<name>]`, `triggerers`, `max_rework_rounds` (≤ 5), `twin_rounds`,
`spec_min_paths`, `reviewer_agent` / `reviewer_model`, `extra_protected`, `external_checks`, `test_command`, `[scope]`, `chat_platform` with `[gchat]` / `[slack]` / `[teams]`,
`[[schedule]]`. `auto_merge = true` is rejected.

Running it: `factory -c factory.toml serve` listens on `127.0.0.1:<port>` for the chosen chat platform (expose it over HTTPS), polls open PRs every
minute and starts due schedules. Other commands: `bench`, `diagnose <task>`, `release`, `tasks`, `metrics`, `audit-verify`, `doctor`.

## Status against the roadmap

Each phase's **exit gate is a live run on a real repo; none has been run.** What exists is the base each phase stands on.

| Phase | Built | Not yet |
|---|---|---|
| 0 Salvage the engine, shelve the package | OrbStack (Docker) is the only engine and lives in `sandbox/`; Jev and the `selfheal` package are gone (tag `selfheal-final`); safety rules written; triage test bench (`TriageBench`) | A triage bench from real incidents (Q13); the live sandbox smoke (needs OrbStack running and a Claude credential) |
| 1 Core loop on GitHub | The whole loop, the `gh` draft-PR publisher, and the watcher (CI, human pushes, merge and close) | GitHub issue intake; a live run on a real repo; a person's "changes requested" feeding rework |
| 2 Chat front door | Google Chat endpoint (verified requests, thread-true posts), commands, repo routing, answers that resume a task, `factory serve` | A live chat app on each platform |
| 3 Knowledge + twins | Opt-in twins that discuss then build after a `go`; CODEOWNERS and git-history profiles; folder conventions; the weekly `retro` | Code index, past PRs and chat decisions (Q4); chat/GitHub identity map (Q21) |
| 4 Multiplayer + more platforms | Adapter interface the others plug into | **Next stage:** live view, steering, Teams and Slack servers (Q7) |
| 5 Hardening + pilot | Audit chain, secret refusal, metrics | Operator auth, rate limits, threat model, install, a pilot team |
