# Status

What is built, what is pending, and what has never been run live. Updated 2026-12-07. Decisions and their defaults are in
[OPEN_QUESTIONS.md](OPEN_QUESTIONS.md).

## Done

**Pipeline** (triage, gate, clarify, spec, decompose, plan, claim, worktree, implement and rework, checks, blind review, draft PR, CI watch).
Code enforces the rules; skills are instructions. A human merges every PR. Rework cap is 3, hard maximum 5.

**Sandbox.** Docker via OrbStack, throw-away internal network, egress allowlist proxy, read-only root, one workspace mount, no capabilities.

**Agents and sign-in.** Claude builds, Codex reviews (a different model), or Claude reviews if Codex is absent. Subscription sign-in only, no
API keys: the Claude token and the Codex login. Saved in a 0600 file in the state directory, never in `factory.toml`.

**Chat, plug and play.** Google Chat, Slack and Microsoft Teams behind one `Platform` and one inbound server, chosen by `chat_platform`.
Requests are verified (RS256 JWT for Google Chat and Teams, HMAC for Slack). Replies go into the right thread.

**Conversation layer.** Plain words go straight to Claude Code in the sandbox, one worktree per conversation; asking for a PR runs the
gate, checks and blind review, then opens a draft PR. `@factory build`, `go`, `twin on|off`. Repo routing by name. Opt-in twins that discuss and then build after the person
says `go`. Answers resume a task.

**Setup wizard.** `factory setup` opens a desktop window (pywebview, page and fonts bundled, no server or port): machine checks, sandbox build, Claude and Codex sign-in, people and
repos, chat platform with steps, save, start. No terminal questions, no browser page, no port opened. Secret fields are masked.

**Coordinator API (slice 1 of the team split).** Shared task store, per-repo file claims, one audit chain and a job queue with leases, served
to workers over HTTP. A worker can only act on the job it has leased.

**Always-on twin ([PLAN_TWIN.md](PLAN_TWIN.md) phases 1-3).** A persona per twin, distilled on the person's device from transcript exports
and thread logs, never quoting them (`persona.py`, refreshed by the weekly retro). Consent once at setup (`twins = [...]`), `twin pause|resume`.
A message nobody addressed to the factory is read: "hand this to my twin" makes the writer's twin take the thread over; a feature or a bug
fix is picked up, announced and built in the twin's own name, once per thread (`intake.py`). Review rounds happen on the PR: findings as a
bot review comment marked as Codex's, fixes as commits, a clean review marks the PR ready; a person's "changes requested" feeds rework.

**One-click chat setup (phase 4).** Slack app from a manifest plus "Add to Slack" (the hub stores the bot token at `/slack/oauth`); Teams via
`az` plus the app package zip; Google Chat posts through the Chat API with a service account (no webhook per space). `public_url` is the
hub's endpoint; the tunnel is for testing and self-hosting.

**Vcs seam (phase 5).** `vcs.py`; GitHub implements it. Azure DevOps and Bitbucket wait until GitHub has run live.

**Multiplayer ([PLAN_MULTIPLAYER.md](PLAN_MULTIPLAYER.md) M1-M4).** Coordinator state in SQL (`db.py`: SQLite, or Postgres with psycopg on the
hub), several workers at once, takeover of a silent twin's piece. `workforce.py`: contract-first split, ownership-checked checkpoints merged
into `factory/<feature>`, change requests to the owner, the revert safety net, single-writer leases, migration numbers, then one combined
review and one draft PR with every person as co-author. Served to workers over the coordinator's HTTP API.

**Ops.** Schedules (retro and others), diagnose, release notes, a triage bench, metrics, audit verify.

**Docs.** INSTALL.md, README.md, SAFETY.md, SKILLS.md, OPEN_QUESTIONS.md, CHANGELOG.md. 185 tests pass.

## Pending

**Team architecture (decided: one shared chat app, twins as named voices, each developer's own Claude login on their machine, Codex on a central VM).**
1. Worker client: connects out to the coordinator, leases its person's jobs, runs the existing pipeline with remote state. (Slice 2)
2. Wire the coordinator into `factory serve` and the config (`[coordinator.workers]` tokens).
3. The chat service enqueues a job for the requester's worker instead of running the pipeline itself.
4. Twin reasoning runs on the developer's machine, speaking as a named voice; assignment chosen by code (ownership, availability), a human says `go`.
5. Setup page mode: solo or team.
6. Codex reviews raised PRs on the VM; a person's "changes requested" feeds rework.
7. Graphify: repo graph per repo and a skill that consults it. Needs a look at how Graphify stores its graph and whether it can be mounted read-only.

**Not built.** Log watcher for incidents, GitHub issue intake, an offline twin, parallel tasks, a chat-to-GitHub identity map, operator auth and
rate limits, a PyPI release pipeline, TLS for the coordinator (put a proxy in front).

**Phase 2.** Multiplayer: live view of a task and steering it mid-run.

## Never run live

- Everything in PLAN_TWIN.md and PLAN_MULTIPLAYER.md: no live space, no live PR review rounds, no real Slack/Azure/Google setup, no
  Postgres hub, no two real machines. The "done when" checks of both plans are still to do. Transcripts are read from exported files: the
  Teams, Meet and Slack transcript APIs are not called. Only Slack reads plain channel messages and whole threads; Google Chat and Teams
  apps only see messages that mention them, so the proactive twin and the platform read of a thread (OQ22) work on Slack only today.
- The worker client (slice 2) does not call the workforce operations yet, and nothing starts a `split` from chat yet.

- A full task with a real Claude login (needs you to sign in on your machine).
- `claude setup-token` and `codex login` as driven by the setup wizard (how they print and prompt is from their docs). The Codex login on this
  machine is stale.
- The Google Chat event shape and webhook, Slack and Teams against real apps.
- The Codex flags and hosts, the skills against a real model.
- Whether the plan terms allow a shared Codex account across an organisation.

## Run it

```bash
cd factory
../.venv/bin/python -m pytest -q          # 185 tests
factory setup                              # the setup wizard (desktop window)
```
