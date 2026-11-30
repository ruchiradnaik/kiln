# Open questions

Decisions the plan leaves open, plus the ones building the base turned up. Each has the default the code uses today, so nothing blocks.

## From the plan

1. **Offline developers.** Does a twin only advise when its human is offline, or act for them (answer questions, pick up tasks)?
   *Default: advise only.* `TwinProfile.perform` allows `discuss` and `propose` and nothing else.
2. **First customer.** Solo dev, a 5–20 person startup, or an enterprise on Teams? *Default: a small team; one repo.*
3. **Which chat platform ships first?** *Default: Slack, behind `chat.ChatAdapter`; Teams and Google Chat use the same `McpChatAdapter`.*
4. **Twin creation and consent.** How are twins built and kept current, and does each developer opt in? *Default: opt-in only
   (`consent=False` until given); profiles built from CODEOWNERS and git history (`twins.build_profile`). Review comments and chat
   decisions are not ingested yet.*
5. **Reviewer model.** A different model or configuration from the implementer? *Default: the same; `reviewer_model` in `factory.toml`
   is read but `engine.sandboxed_runner` does not pass it yet.*
6. **N, the rework cap.** *Default: 3, hard maximum 5.* Needs real tasks to tune.
7. **Multiplayer in v1.** Live session view and steering mid-task? *Default: neither; the thread shows plan, escalations and the merge
   brief only.* Steering needs a way to deliver a message into a running `claude -p` session (`--resume` / streaming input).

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
12. **MCP tool names.** Each platform's MCP server names its post/read tools differently; they are configuration of `McpChatAdapter`.
    Which servers do we standardise on, and who runs them?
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
20. **Merge detection.** `record_merge` takes a human actor; nothing watches GitHub yet to call it, set `human_edits`, or feed CI results to `on_ci`.
