# Plan 1: The always-on twin, one-click setup, the PR review loop

Covers paths 1 and 2 of the vision (2026-12-07): a digital twin with its person's persona finds work or takes it over from a thread,
builds it, Codex reviews it on the PR, and the result is reported back in chat. Setup of the chat platform takes one or two clicks.
Multiplayer is [PLAN_MULTIPLAYER.md](PLAN_MULTIPLAYER.md).

## Today

- `twins.py`: profile from CODEOWNERS and git history; `@factory twin on|off`; discusses, posts `PROPOSAL:`, builds after `go`.
- `review.py`: Codex blind review inside the factory; rework capped at 3 (max 5). Findings never reach the PR.
- `github.py`: `gh` draft PR + watcher. GitHub only.
- `wizard.py`, `setup_ui/`: Google Chat needs a webhook URL per space pasted into an env var; Slack and Teams need tokens pasted.
- `tunnel.py`: a named Cloudflare tunnel kept alive by `factory serve`.

## Phases

### 1. Persona
- New `persona.py`: ingest meeting transcripts and the person's chat messages; distil a style profile (tone, how they delegate,
  what they push back on, recurring decisions). Runs on the person's own device; only the profile is kept, there (T3). Refreshed
  by the weekly `retro`.
- `twins.TwinProfile` gains `persona`; the `twin` skill prompt uses it. Every twin message stays labelled as the twin.
- Done when: a twin's replies on a sample thread are judged "sounds like the person" by that person, on 10 sampled messages.

### 2. Implicit activation (no `twin on/off`)
- Consent once, at onboarding in the setup wizard; `twin on/off` becomes `twin pause/resume` only.
- Handoff (path 2): a classifier spots "hand this to my twin" / "@twin take it from here"; the twin reads the whole thread through
  the platform API (replaces the local thread log, OQ22) and continues.
- Proactive (path 1): the twin reads every message in its spaces, classifies feature / bug fix / other (T5); acts only on the first two, announces what it found
  and what it will do.
- Approval: none, except when `gate.py` flags infra, design or contract; then it asks its owner and waits (T6).
- Done when: both paths run end to end on one live space without anyone typing a factory command.

### 3. Review on the PR
- `review.py` posts Codex findings as PR review comments (bot identity); rework reads unresolved comments back from the PR.
- A person's "changes requested" feeds rework too (open since Phase 1 of the roadmap).
- Merge: a person merges (T1). Codex passing only marks the PR ready.
- Chat gets: PR opened, each review round, merged or escalated.
- Done when: a PR shows Codex comments, the fix commits, a clean second review, and the outcome posted in the thread.

### 4. One-click chat setup
- Slack: app manifest with the tunnel URL baked in + "Add to Slack" OAuth button; the wizard stores the bot token.
- Teams: generate the app package zip; register the bot with `az` or the Developer Portal API; one admin-consent click.
- Google Chat: post with the Chat API (service account) instead of per-space webhooks; creating the app stays manual, guided by
  the wizard step by step (T11).
- Endpoint: the hosted hub's own HTTPS URL. The Cloudflare tunnel stays only for testing and self-hosted installs (T12).
- Done when: a fresh machine reaches "bot replies in a space" in at most two clicks per platform after sign-in.

### 5. VCS adapter
- `github.py` goes behind a `Vcs` interface (open PR, post review comments, read comments, watch CI, detect merge).
- Azure DevOps and Bitbucket adapters, chosen by config, plug and play (T14). Built after GitHub is proven live.

## Order

1 and 2 together (2 needs the persona to be useful), then 3, then 4. 5 last. Phase 3 can start in parallel with 1.

## Decisions (2026-12-07)

- T1. **Human merge.** Codex passing makes the PR ready; a person merges. SAFETY.md unchanged, `auto_merge = true` stays rejected.
- T2. **Transcripts from Teams, Google Chat (Meet) and Slack (huddles).** One reader per platform, the same three as the chat connectors.
- T3. **The persona stays on its person's device.** Raw transcripts and messages are read there, distilled there into a profile with no raw
  quotes, and the raw input is not kept. The hub never stores either; the profile goes into the twin's prompt per task only.
- T4. **The twin delegates to humans and to agents.** Every message is still labelled as the twin.
- T5. **A task is a feature or a bug fix.** Anything else the twin leaves alone.
- T6. **The twin's owner approves** infra, design and contract changes.
- T7. **Several twins may take a handoff, each with its own task.** Work is split only as far as it needs to be: no extra twins
  pulled in just to give them work. The split is the coordinator's (PLAN_MULTIPLAYER.md, M2).
- T8. **One Claude subscription per person.** Each twin runs on its owner's token. Changes OQ5's "one token per install".
  The Codex reviewer keeps one shared login per install (OQ5): it is nobody's twin.
- T9. **Codex reviews; the GitHub App bot posts the comments.** Codex has no GitHub identity of its own; each comment is marked as
  Codex's review.
- T10. **No extra concern about channel-history scopes**, since the persona never leaves the device (T3).
- T11. **Google Chat app creation stays manual.** The wizard walks through the console steps; Slack and Teams are automated.
- T12. **The Cloudflare tunnel is for testing and self-hosted installs only.** The hosted product receives chat events on the hub's
  own public HTTPS endpoint; no tunnel.
- T13. **Teams consent unchanged.**
- T14. **Azure DevOps and Bitbucket both plug in** behind the `Vcs` interface, chosen by config like the chat platform.

Existing questions that still apply: OQ1 (twin while offline), OQ21 (chat vs GitHub identity), OQ22.
