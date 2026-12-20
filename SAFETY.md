# Safety rules that never bend

The first document of Kiln. Each rule names where code enforces it and the test that fails if it stops holding. A skill is an
instruction the model usually follows, not an enforcement, so none of these rests on a skill alone.

| # | Rule | Enforced in | Test |
|---|------|-------------|------|
| 1 | A human merges every PR. Auto-merge is never on. | `config.load` rejects `auto_merge`; the pipeline opens **draft** PRs, marks one ready for review only after a clean blind review (`gh pr ready`), and has no merge call; `TaskStore.transition` accepts `merged` only from a human actor | `test_rule1_*`, `test_a_task_goes_from_chat_to_a_draft_pr_and_only_a_human_merges_it` |
| 2 | Infra, design and API contract changes go to humans. | `gate.py` (paths and diff content) and triage classes `infra`/`design`/`contract`; twins hand these over (`twins.debate`) | `test_hard_escalation_rules`, `test_triage_classes_*`, `test_twins_debate_*` |
| 3 | Payment-related code is never changed without a human decision. | `gate.PAYMENT` runs on triage's predicted paths and again on the real diff | `test_hard_escalation_rules`, `test_the_real_diff_is_gated_again_*` |
| 4 | One worktree and one fresh session per task; no session carries over between tasks. | `Worktrees.create` refuses an existing worktree; on the host runtime a task's stages (triage, plan, implement, rework) continue the task's one Claude Code session, which starts empty (`pipeline._Audited`, `Task.session`); the Codex review is always a session of its own, so it stays blind; in the sandbox every agent call is a new session | `test_every_agent_call_is_a_fresh_audited_session`, `test_host_stages_share_one_session_per_task` |
| 5 | No tokens or secrets reach an agent but its own sign-in. | `agent_runtime = "host"` (the default): the person's own Claude Code and Codex, with every credential-looking variable but the Claude token removed (`hostagent.host_env`), push/merge/ready denied as tools, Codex in its read-only sandbox. **Weaker than the container: the agent can read the person's files.** `agent_runtime = "sandbox"`: the container (`sandbox/runner.py`: no env but what a role names, no home, allowlisted egress) and `agents.assert_no_secrets` | `test_host_*`, `test_rule5_*`, `tests/test_sandbox.py` |
| 6 | Scope limits and escalation rules are set by Kiln, never by the agent; triage cannot override them. | `config.py` (operator file only), `gate.combine` (escalation is sticky; config only adds rules) | `test_extra_rules_add_and_nothing_removes_the_built_ins`, `test_escalation_is_sticky_*` |
| 7 | Checks are never loosened to get a change through. | `checks.py` built-ins cannot be disabled; test-tampering check flags deleted, loosened, skipped or edited tests | `test_tampering_*`, `test_red_to_green` |
| 8 | The rework loop is capped at N rounds, then a person. | `config.HARD_MAX_ROUNDS` (5) and `Pipeline.build` | `test_the_rework_cap_hands_the_task_to_a_person`, `test_rule7_the_rework_cap_has_a_hard_maximum` |
| 9 | No `[bot]` account and no twin can approve or trigger human-only steps. | `actors.require_human`, `triggers.may_trigger`, `twins.TwinProfile.perform` (a twin can discuss, propose and build; never approve, merge, commit or push) | `test_a_bot_login_is_never_a_human`, `test_only_listed_humans_can_trigger_from_chat`, `test_rule9_*`, `test_a_twin_can_build_but_never_approve_merge_or_commit` |
| 10 | Code never leaves the team's infrastructure; only metadata may go to a hosted service. | everything runs locally; the audit log is a local file and redacts tokens; nothing in the package posts code anywhere but the team's own git remote and chat thread | `test_the_audit_log_is_tamper_evident_and_redacts_tokens` |
| 11 | Project → Feature → Task → Session → Worktree. A project's shared knowledge lives in its repository, never in a session. Each task execution has one Claude Code session, kept across all its stages and resumed only inside that task's own worktree; it is never handed to another task or feature, and a split gives every part a fresh session and worktree. Codex reviews in sessions of its own. A finished task keeps its record and audit history, not its conversation. A worktree is removed only when its task is merged or closed and nothing in it is uncommitted or on no remote. | `Task.session`, `Task.feature`, `pipeline._Audited` (refuses a session outside its worktree), `Pipeline.recover`, `Worktrees.remove_if_safe` | `test_rule11_*` |

## Also true, by construction

- **Untrusted text is data.** Chat messages, issues and logs enter every prompt inside `<untrusted-NONCE>` markers (`triage.wrap_untrusted`),
  and the triage skill is asked whether the text tries to instruct an agent; a yes goes to a person.
- **Fail closed.** An unreadable triage or review answer, a crashed agent, an unanswered finding, an unavailable claim: each ends as an
  escalation or a wait with reasons, never as a pass.
- **Every action is audited**: who triggered it, the role, the session, the cost. The log is hash-chained (`kiln audit-verify`).
- **Twins act in their own name, labelled.** Every twin message reads `[twin of <developer>]`; a twin exists only with its developer's own
  consent (`twins = [...]` at setup, or `@kiln twin on`; `off` deletes it and its persona; `pause` stops it). An always-on twin may start a
  feature or a bug fix it read in a thread, or a thread its person handed to it, as a task whose actor is the twin, never the person
  (`triggers.twin_may_start`: only when its person may start work). The task passes the same gate, checks and review as any other; infra,
  design and contract stops go to the twin's person, and a chat answer still cannot lift them.
- **A chat answer cannot lift a hard stop.** An answer to a question starts a new task from the original request plus the answer; triage and the
  gate run again from scratch, and escalations from the gate are not resumable by chat at all.
- **Requests to the chat endpoint are verified** before anything is read: Google Chat and Teams by RS256 JWT (signature, issuer, audience, expiry), Slack by HMAC signature with a five-minute window.
  The Kiln hub (`chat_platform = "kiln"`, `hub.py`) by a per-person token, kept only as its sha256, revoked at once by `kiln team remove`;
  the author of a message is the token's person, never the request's; plain HTTP is refused off the hub's own machine; each token is
  rate-limited. A person sees a group's threads only from when an owner added them.
- **Repository access goes to GitHub only on an owner's press** (*Invite to repositories*): `push`, never maintain or admin, with the hub
  operator's own `gh`. Removing someone takes back only what Kiln itself invited them to, and only when the owner asks. Every invite,
  join, add, repository invitation and removal is an audit event naming who did it (`team.py`).
- **Setup is a desktop window, not a web page**: `kiln setup` runs no server and opens no port, so credentials are never typed into a
  browser page and no other process or site can reach the setup.
