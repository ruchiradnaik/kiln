# Kiln

**A software factory that lives in your team's chat.** Ask in Google Chat, Slack or Microsoft Teams, or with no chat app in the Kiln desktop app; your own Claude Code builds
the change on your machine, guided by the Kiln skills, and Codex reviews it blind; **a person merging the pull request is the only way code reaches `main`.** Kiln also reads
your services' logs and turns a failure that keeps happening into a tested fix in a draft PR.

Site: **https://kiln.ruchiradnaik.dev/**

```bash
curl -fsSL https://kiln.ruchiradnaik.dev/install.sh | sh                                   # macOS, Linux
powershell -ExecutionPolicy ByPass -c "irm https://kiln.ruchiradnaik.dev/install.ps1 | iex"  # Windows
```

The installer puts the `kiln` command on your machine (an isolated install of this release, with [uv](https://docs.astral.sh/uv/)), adds
a Kiln app, and opens the setup wizard: machine check, sign-in with your own Claude and ChatGPT subscriptions (no API keys), people and
repositories, models, chat platform, and the Kiln skills into your Claude Code. macOS, Windows and Linux. Details, the manual install and running it as a service: [INSTALL.md](INSTALL.md).

## What happens

```
chat  @kiln build X ─▶ worktree + one Claude Code session (kiln:work: triage, clarify, spec, split, plan, build)
   ▲                         │ stops for a person              │ diff
   │ progress, escalations,  ▼                                 ▼
   │ merge brief          a person ◀── cap ── rework (same session) ◀── gate + checks + locks (code) ─▶ Codex, blind
   └──────────────────────────────────────────────────────────── draft PR ─▶ CI ─▶ ready ─▶ a person merges
```

- **Your twin** (opt-in, labelled as yours) talks a request through and proposes what it would build; `@kiln go` starts it.
- **One session per task** (your own Claude Code, with the Kiln skills): it triages, plans and builds test-first in the task's own git
  worktree, and keeps the same session for rework. Unrelated tasks never share context; the project's knowledge stays in the repository.
  The skills ask it to stop for payment, infra, design and API changes; the gate checks the real diff anyway.
- **Checks are code**: test tampering, scope limits, secret and dependency scans, red-to-green for bug fixes, your own commands.
- **Codex reviews blind**, in a session of its own: it sees the diff, the evidence and your conventions, never Claude's reasoning.
- **A draft PR** opens with a merge brief; a clean review marks it ready. Kiln has no merge call.
- **Self-healing**: `[[logs]]` sources are tailed; a failure shape over its threshold opens an incident task through the same pipeline.

The rules, where code enforces each one and the test that proves it: [SAFETY.md](SAFETY.md). The Kiln skills on their own, in any Claude Code: `claude plugin marketplace add ruchiradnaik/kiln`, then
`claude plugin install kiln@kiln`. What is built and what has run live:
[STATUS.md](STATUS.md). Skills per stage: [SKILLS.md](SKILLS.md). Open decisions: [OPEN_QUESTIONS.md](OPEN_QUESTIONS.md).

## Develop

```bash
python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt -e .
.venv/bin/python -m pytest -q        # real git repos, scripted agents, a fake container engine: no model, no network
claude plugin marketplace add "$PWD" && claude plugin install kiln@kiln   # the skills from this checkout
orb start && .venv/bin/kiln sandbox-build   # only for agent_runtime = "sandbox": the container image
.venv/bin/kiln doctor
```

`kiln.toml`: see [kiln.example.toml](kiln.example.toml). `kiln serve` listens on `127.0.0.1:<port>` for the chosen chat platform
(expose it over HTTPS), watches open PRs and the configured logs every minute, and starts due schedules. Other commands: `setup`, `update`,
`bench`, `diagnose <task>`, `release`, `tasks`, `metrics`, `audit-verify`, `gate`, `persona`. The `factory` command is the same program
under its name before v1.

## Layout

| Module | Plan component |
|---|---|
| `triggers.py`, `chat.py` | Chat adapters, the explicit trigger (`@kiln build X`, or a reaction on a proposal); the log watcher is `incident_trigger` |
| `pipeline.py` | Orchestrator: runs the stages (clarify, spec, decompose, plan, build, review), audits each one |
| `service.py`, `repos.py` | The conversation: plain words go straight to Claude Code (one worktree per conversation, a PR through the same gate and review on ask); `build` requests, which repo, the twin's discussion and the person's `go`, answers that resume a task |
| `inbound.py`, `platforms.py` | The one inbound server and the platform picked by `chat_platform` |
| `local.py`, `hub.py`, `team.py`, `chatwin.py` | The Kiln app as the chat: This computer (`local`), or a shared hub (`kiln`) with its `/c/` API, invites, groups, people and repository invitations |
| `gchat.py`, `slack.py`, `teams.py` | The three chat connectors: verified inbound requests, thread-true posts, thread log |
| `github.py` | The draft-PR publisher (`gh`) and the watcher: CI, human pushes, merge and close |
| `schedule.py`, `release.py`, `diagnose.py`, `bench.py` | Scheduled upkeep and the weekly retro, release notes, the audit timeline of a task, the triage bench |
| `desktop.py`, `setup_ui/`, `wizard.py` | `kiln setup`: the desktop setup wizard (machine checks, sign-in, repos, chat), and the `kiln.toml` it writes |
| `wiring.py` | The production assembly (`kiln serve`): agents, GitHub, the chat platform, schedules, recovery, worktree retention |
| `hostagent.py` | Agents on this machine: your own Claude Code (dontAsk, push and merge denied, no Kiln secrets) and Codex (read-only); installs the kiln plugin |
| `tasks.py`, `claims.py`, `worktrees.py` | Task state machine, file-level claims, one git worktree per task |
| `skills/*/SKILL.md`, `.claude-plugin/` (in the package) | The kiln plugin: `work` and the stage skills it uses (triage, clarify, spec, decompose, plan, implement, debug, verify, incident, maintain, rework), twin, retro, diagnose, and the `using-kiln` index. `codex_skills/review` is the reviewer's, not in the plugin. See [SKILLS.md](SKILLS.md) |
| `triage.py`, `gate.py` | Triage verdict (with the prompt-injection and out-of-scope question) and the deterministic hard escalation rules |
| `checks.py` | Checks stage: test tampering, scope limits, secret/pattern/dependency scans, red-to-green, the repo's own commands |
| `review.py` | Blind reviewer (diff + evidence + conventions only) and the rework protocol |
| `merge_brief.py` | Risk, what changed, the PR split in reading order |
| `twins.py`, `knowledge.py` | Twin profiles (consent, CODEOWNERS, git history), capped debate; per-folder conventions |
| `audit.py`, `metrics.py` | Hash-chained audit log; merged without human edits, rework rounds, time to PR, escalation rate, cost |
| `sandbox/`, `engine.py` | Where agents run: `engine.py` picks this machine (hostagent.py) or, with `agent_runtime = "sandbox"`, Claude Code in a network-isolated Docker container with an allowlisted egress proxy and no secrets |

**Preview (opt-in):** team runners on GitHub Actions (`runners.py`, `worker.py`, `coordinator.py`). Each person's work runs as a job on a
just-in-time runner on their own machine; when that machine is offline, incident fixes can run on a GitHub-hosted runner with that
person's own token.

## License

Apache-2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
