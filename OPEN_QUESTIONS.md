# Open questions

Decisions the plan leaves open, plus the ones building the base turned up. Each has the default the code uses today, so nothing blocks.

## From the plan

1. ~~Offline developers~~ **Decided: the twin discusses with its person, then does the task.** `service.py`: the twin talks the request
   through in the thread (capped at `twin_rounds`), posts one `PROPOSAL:`, and builds only when that person replies `go`
   (`TwinProfile.perform("build")`, audited as `twin.build`). It still cannot approve, merge, commit or push, and it never decides infra,
   design or contract changes. Not built: a twin acting while its person is offline and nobody says `go`.
   **Decided 2026-12-07: the offline fallback uses the incident owner's own token.** Work runs on just-in-time self-hosted runners on the
   person's machine (`runners.py`); when that machine has not asked for work for 15 minutes, an *incident* (only) runs on a GitHub-hosted
   runner with the Claude and worker tokens its owner stored as repo secrets themselves (`factory hosted-token --yes`). No stored token:
   it waits for a machine. Risk the owner accepts: anyone who can edit the repo's workflows can use those secrets.
2. ~~First customer~~ **Decided: an open-source package other teams install, for solo developers and for teams alike** (INSTALL.md, `factory init`).
   Hosted and enterprise-on-Teams are out. Also decided:  the factory
   knows which repo to work on (`[repos.<name>]` with a description, `repos.route`): named in the request, or the only one, or it asks.
3. ~~Which chat platform ships first?~~ **Decided: plug and play, by config.** Google Chat, Slack and Teams each ship as a connector (`gchat.py`, `slack.py`, `teams.py`) behind `chat.Platform`; one platform per install (`chat_platform`). Slack and Teams are unverified against live apps. `chat.McpChatAdapter` is no longer used by the wiring.
4. ~~Twin creation and consent~~ **Decided: opt-in.** `@factory twin on` / `off`, by the developer themselves (`twins.TwinStore`); profiles
   are built from CODEOWNERS and git history. Review comments and chat decisions are not ingested yet (the `retro` loop is the way in).
5. **Reviewer model.** **Decided: a different model, Codex.** `reviewer_agent = "codex"` and `reviewer_model` in `factory.toml`; the sandbox
   runs `codex exec` against `api.openai.com` only, read-only mount. It signs in with the Codex subscription login only (`codex login`; a throw-away copy of the auth file is mounted for the one review); the builder uses the Claude subscription token only (`claude setup-token`). **No API keys anywhere** (decided 2026-12-03); one token and one login per install, shared by everyone who triggers work. Whether a plan's terms allow a shared service is unchecked. `reviewer_agent = "claude"` is the fallback. **Unverified against a live Codex**: the flags
   (`--dangerously-bypass-approvals-and-sandbox`, because the container is the sandbox and Codex's own needs Landlock) come from its documentation, not from a run. Codex has no tool allowlist or cost cap; the read-only mount and the timeout bound it.
6. ~~N, the rework cap.~~ **Confirmed: 3, hard maximum 5.** Needs real tasks to tune.
7. **Multiplayer in v1.** **Decided: the next stage.** Today the thread shows plan, escalations and the merge brief, and a person's reply
   answers the factory's questions; live view and steering mid-task need a way to deliver a message into a running session.

## From building the base

8. ~~Engine extraction~~ **Done.** The sandbox, container abstraction and egress proxy live in `softwarefactory/sandbox/`; the factory imports nothing
   from `selfheal`. Not extracted (re-implemented small in `review.py`, `checks.py`, or not yet needed): the GitHub App identity
   (`github_auth`), the guardrail test image (`GuardSandbox`: checks run the repo's own commands on the host today, Q20), compose files.
9. ~~Jev removal~~ **Done.** `jevbrief-eval/` (the `selfheal` package, its pipeline, wizard, evaluation fixtures, release workflows) is
   deleted from the tree; it stays in git history at the tag `selfheal-final`. The factory is skill-based: decisions are skills plus code gates.
   The evaluation fixtures that gave 0-unsafe on the old gate are therefore gone with it; rebuild a triage bench from real incidents (Q13).
10. **New repo or this one?** The plan says "the first document of the new repo". The factory lives in `factory/` of this repo for now.
11. **Who can trigger?** `triggerers` is an explicit list of chat user ids; empty means nobody. Per-channel and per-repo rules
    (Phase 5 "per-team settings") are not modelled.
12. ~~MCP tool names~~ **Moot:** Slack and Teams talk to their own APIs directly, so no MCP server is needed.
13. **Existing tests.** The tampering check lets a task *add* tests (new files, pure additions) but flags any edit or removal of an
    existing test line. Is adding a test function to an existing file always fine? Is renaming ever?
14. **Dependency and secret scanners.** Built-ins are regex and manifest-diff only. Real scanners (gitleaks, pip-audit, semgrep) can
    be added through `external_checks`; which ones are mandatory?
15. **High-risk code.** `gate.HIGH_RISK` escalates anything that looks like auth, session or token code by path and keyword. Too broad,
    too narrow? Money, session and internet-facing code need a repo-specific list.
16. **Rework protocol strictness.** A fixed finding must name a failing test and a fix; whether that test really fails without the fix
    is only checked for the task's *new tests as a whole* (red-to-green), not per finding.
17. **Claims when blocked.** A task that cannot claim its files waits in `planned`; nothing retries it yet. Queue, poll, or ask the human?
18. **Cost caps.** Per-call caps exist (`max_cost_usd`); per-task and per-day budgets do not.
19. **Where state lives.** Tasks, claims and the audit log are local files. A team service needs a shared store.
20. ~~Merge detection~~ **Done** (`github.watch_once`, polled by `factory serve`): CI result to `on_ci`, a pushed head to `human_edits`, the merger's
    login to `record_merge` (a bot merger is refused and logged), a closed PR to `closed`. Not handled: a person's "changes requested" on the PR.

## From building the wiring

21. **Chat identity and GitHub identity are different.** `triggerers` and twin ids are the chat email (Slack: the email Slack has; Teams: the Entra object id, because Teams sends no email); CODEOWNERS and `record_merge` use
    GitHub logins. A twin's ownership therefore comes from git history (by email) more than from CODEOWNERS. Needs a small people map.
22. **Chat shortcuts** (Google Chat first; Slack replies need the bot in the channel; Teams replies need a first message from that conversation so the service URL is known). Google Chat (`gchat.py`): one incoming webhook per space (so one space per webhook, URL kept in an environment variable); a reply
    in a thread must @mention the app to reach it; the app is reached over HTTPS you expose (a tunnel or proxy; the server binds 127.0.0.1);
    the thread history is a local log, not read from Chat. The endpoint format was written from Google's documentation and is unverified against a real app.
23. **One worker.** The service runs one task at a time (the task store, claims and audit log are not safe for concurrent writers), so
    `decompose`'s parallel tasks run one after another. Parallel needs locks on those three.
24. **Scheduled and incident tasks have no thread.** They post into the platform's ops target (`ops_space`, `ops_channel` or `ops_conversation`) (a new thread per post, since webhooks cannot reuse a
    thread that was not started by them). The log watcher that produces incidents is still only `incident_trigger`.
25. **`decompose` depends on the model's path lists.** Code refuses a split whose paths overlap, but cannot know a path list is complete; the
    gate and claims still run per task on the real diff.
26. **Setup page runs real sign-in commands.** `factory setup` runs `claude setup-token` and `codex login` under a terminal and reads the
    token from `claude setup-token`'s output. How they print and prompt is from their docs, not a live run; the paste box is the fallback.
