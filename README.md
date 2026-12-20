# Kiln

**A software factory that lives in your team's chat.** Ask in Google Chat, Slack or Microsoft Teams, or with no chat app on a chat page on your own machine; agents plan, build, test and review
the change in a sandbox on your own machine; **a person merging the pull request is the only way code reaches `main`.** Kiln also reads
your services' logs and turns a failure that keeps happening into a tested fix in a draft PR.

Site: **https://ruchiradnaik.github.io/kiln/**

```bash
curl -fsSL https://ruchiradnaik.github.io/kiln/install.sh | sh                                   # macOS, Linux
powershell -ExecutionPolicy ByPass -c "irm https://ruchiradnaik.github.io/kiln/install.ps1 | iex"  # Windows
```

The installer puts the `kiln` command on your machine (an isolated install of this release, with [uv](https://docs.astral.sh/uv/)), adds
a Kiln app, and opens the setup wizard: machine check, sign-in with your own Claude and ChatGPT subscriptions (no API keys), people and
repositories, chat platform. macOS, Windows (Docker Desktop) and Linux. Details, the manual install and running it as a service: [INSTALL.md](INSTALL.md).

## What happens

```
chat  @kiln build X ─▶ triage skill ─▶ hard gate (code) ─▶ plan ─▶ claim files ─▶ worktree + fresh session
   ▲                                          │ escalate                                   │ implement
   │ plan, progress, escalations,             ▼                                            ▼
   │ merge brief (one thread per task)     a person ◀── cap reached ── rework ◀── checks (code) ─▶ blind reviewer
   └──────────────────────────────────────────────────────────────────── draft PR ─▶ CI ─▶ ready ─▶ a person merges
```

- **Your twin** (opt-in, labelled as yours) talks a request through and proposes what it would build; `@kiln go` starts it.
- **One agent builds** (Claude Code) in a fresh git worktree and a fresh session, in a network-isolated container with no secrets.
- **Checks are code**: test tampering, scope limits, secret and dependency scans, red-to-green for bug fixes, your own commands.
- **A second model reviews blind** (Codex, or Claude without it): it sees the diff, the evidence and your conventions, never the plan.
- **A draft PR** opens with a merge brief; a clean review marks it ready. Kiln has no merge call.
- **Self-healing**: `[[logs]]` sources are tailed; a failure shape over its threshold opens an incident task through the same pipeline.

The rules, where code enforces each one and the test that proves it: [SAFETY.md](SAFETY.md). What is built and what has run live:
[STATUS.md](STATUS.md). Skills per stage: [SKILLS.md](SKILLS.md). Open decisions: [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md).

## Develop

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt -e .
.venv/bin/python -m pytest -q        # real git repos, scripted agents, a fake container engine: no model, no network
orb start && .venv/bin/kiln sandbox-build   # once: the sandbox image (Claude Code, Codex and the egress proxy)
.venv/bin/kiln doctor
```

`kiln.toml`: see [kiln.example.toml](kiln.example.toml). `kiln serve` listens on `127.0.0.1:<port>` for the chosen chat platform
(expose it over HTTPS), watches open PRs and the configured logs every minute, and starts due schedules. Other commands: `setup`,
`bench`, `diagnose <task>`, `release`, `tasks`, `metrics`, `audit-verify`, `gate`, `persona`. The `factory` command is the same program
under its name before v1.

## Layout

| Module | Plan component |
|---|---|
| `triggers.py`, `chat.py` | Chat adapters, the explicit trigger (`@kiln build X`, or a reaction on a proposal); the log watcher is `incident_trigger` |
| `pipeline.py` | Orchestrator: runs the stages (clarify, spec, decompose, plan, build, review), audits each one |
| `service.py`, `repos.py` | The conversation: plain words go straight to Claude Code (one sandboxed worktree per conversation, a PR through the same gate and review on ask); `build` requests, which repo, the twin's discussion and the person's `go`, answers that resume a task |
| `inbound.py`, `platforms.py` | The one inbound server and the platform picked by `chat_platform` |
| `gchat.py`, `slack.py`, `teams.py` | The three chat connectors: verified inbound requests, thread-true posts, thread log |
| `github.py` | The draft-PR publisher (`gh`) and the watcher: CI, human pushes, merge and close |
| `schedule.py`, `release.py`, `diagnose.py`, `bench.py` | Scheduled upkeep and the weekly retro, release notes, the audit timeline of a task, the triage bench |
| `desktop.py`, `setup_ui/`, `wizard.py` | `kiln setup`: the desktop setup wizard (machine checks, sign-in, repos, chat), and the `kiln.toml` it writes |
| `wiring.py` | The production assembly (`kiln serve`): sandbox, GitHub, the chat platform, schedules |
| `tasks.py`, `claims.py`, `worktrees.py` | Task state machine, file-level claims, one git worktree per task |
| `skills/*/SKILL.md` (in the package) | Skills per stage: triage, clarify, spec, decompose, plan, implement (+ debug, verify, incident, maintain), review, rework, twin, retro, diagnose, and the `using-kiln` index. See [SKILLS.md](SKILLS.md) |
| `triage.py`, `gate.py` | Triage verdict (with the prompt-injection and out-of-scope question) and the deterministic hard escalation rules |
| `checks.py` | Checks stage: test tampering, scope limits, secret/pattern/dependency scans, red-to-green, the repo's own commands |
| `review.py` | Blind reviewer (diff + evidence + conventions only) and the rework protocol |
| `merge_brief.py` | Risk, what changed, the PR split in reading order |
| `twins.py`, `knowledge.py` | Twin profiles (consent, CODEOWNERS, git history), capped debate; per-folder conventions |
| `audit.py`, `metrics.py` | Hash-chained audit log; merged without human edits, rework rounds, time to PR, escalation rate, cost |
| `sandbox/`, `engine.py` | The engine: Claude Code in a network-isolated Docker container (OrbStack), allowlisted egress proxy, no secrets |

**Preview (opt-in):** team runners on GitHub Actions (`runners.py`, `worker.py`, `coordinator.py`). Each person's work runs as a job on a
just-in-time runner on their own machine; when that machine is offline, incident fixes can run on a GitHub-hosted runner with that
person's own token.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
