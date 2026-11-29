# Software factory

A software factory that lives in the team's chat. Humans decide what to build in Slack, Teams or Google Chat; agents plan, build, test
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
| `pipeline.py` | Orchestrator: runs the stages, audits each one |
| `tasks.py`, `claims.py`, `worktrees.py` | Task state machine, file-level claims, one git worktree per task |
| `skills/*/SKILL.md` | Skills per stage: triage, plan, implement, review, rework |
| `triage.py`, `gate.py` | Triage verdict (with the prompt-injection and out-of-scope question) and the deterministic hard escalation rules |
| `checks.py` | Checks stage: test tampering, scope limits, secret/pattern/dependency scans, red-to-green, the repo's own commands |
| `review.py` | Blind reviewer (diff + evidence + conventions only) and the rework protocol |
| `merge_brief.py` | Risk, what changed, the PR split in reading order |
| `twins.py`, `knowledge.py` | Twin profiles (consent, CODEOWNERS, git history), capped debate; per-folder conventions |
| `audit.py`, `metrics.py` | Hash-chained audit log; merged without human edits, rework rounds, time to PR, escalation rate, cost |
| `engine.py` | The reused engine: `selfheal.sandbox` (Docker via OrbStack, no secrets, allowlisted egress) |

## Run it

```bash
cd factory && ../jevbrief-eval/.venv/bin/python3 -m pytest -q      # 63 tests: real git repo, scripted agents, no model, no network
../jevbrief-eval/.venv/bin/python3 -m pip install -e . && factory -c factory.toml doctor
```

`factory.toml` (all keys optional but `repo`): `repo`, `state_dir`, `base_branch`, `max_rework_rounds` (≤ 5), `triggerers`,
`extra_protected`, `external_checks`, `test_command`, `[scope] max_files / max_added_lines`. `auto_merge = true` is rejected.

## Status against the roadmap

Each phase's **exit gate is a live run on a real repo; none has been run.** What exists is the base each phase stands on.

| Phase | Built | Not yet |
|---|---|---|
| 0 Salvage the engine, shelve the package | Podman removed, OrbStack (Docker) is the only engine; safety rules written; `selfheal-api` frozen (no releases); triage test bench (`TriageBench`) | Jev still lives inside the frozen `selfheal` package (Q9); engine reused by import, not yet extracted (Q8); the old 0-unsafe evaluation fixtures are not yet run against the triage skill |
| 1 Core loop on GitHub | Whole loop on a local repo with the stages above (`test_pipeline.py`) | GitHub issue intake, the draft-PR `Publisher`, CI/merge events, the real `SandboxRunner` wired in a run (Q20) |
| 2 Chat front door | Trigger parsing, MCP adapter, thread notifier, state machine in the thread, incident trigger | A real platform connection and a long-running service |
| 3 Knowledge + twins | CODEOWNERS parsing, consent-gated twin selection, labelled capped debate, folder conventions | Code index, past PRs and chat decisions (Q4), twin prompts |
| 4 Multiplayer + more platforms | Adapter interface the others plug into | Live view, steering, Teams and Google Chat servers (Q7, Q12) |
| 5 Hardening + pilot | Audit chain, secret refusal, metrics | Operator auth, rate limits, threat model, install, a pilot team |
