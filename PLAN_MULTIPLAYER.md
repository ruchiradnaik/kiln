# Plan 2: The multiplayer workforce

Two or more people's twins, on different machines, build one feature together in one workspace, at the same time. Neither waits for
the other to push. No conflicts, no loops of agents correcting each other, one clean PR at the end. Twins themselves are
[PLAN_TWIN.md](PLAN_TWIN.md); this plan works with today's opt-in twins too.

## Today

- `coordinator.py`: job queue with leases and heartbeats per login, per-repo claims, audit append, chat posts, token auth over HTTP.
- `claims.py`: file-level claims with overlap detection. `worktrees.py`: one git worktree per task.
- Limits: one worker at a time (OQ23), local-file state (OQ19), a blocked claim waits forever (OQ17).

## Design

The shared workspace is an integration branch, not shared live files. Agents never touch the same file at once, so git merges are
always clean and there is nothing to fight over.

1. **Contract first.** The planner splits the feature into pieces, one per twin, and commits the shared interfaces (types,
   signatures, API shapes, stubs) to `factory/<feature>` before anyone builds. Each twin builds against the contract, not against
   the other's code, so nobody waits.
2. **Ownership.** Each piece claims its paths through the coordinator. A twin edits only paths it owns. Shared files (M-Q4):
   generated ones (lockfiles, generated code) are never edited by a twin and are regenerated once at integration (M4);
   hand-edited ones (route registries, config) get a short single-writer lease; migrations get their sequence number from the coordinator.
3. **Continuous sync.** Each twin commits small green checkpoints. The coordinator merges them into the integration branch and tells
   the other twins, who rebase. Disjoint paths make every merge trivial.
4. **No loops.**
   - Need a change in someone else's paths? Send a change request through the coordinator; the owner decides. Never edit it.
   - Contract decisions are recorded; a twin cannot reverse one. Changing the contract needs a human.
   - Safety net: a hunk returning to an earlier state stops both twins and asks a human in the thread.
5. **One PR.** When every piece is done: full checks and one Codex review on the combined diff; each finding goes to the twin that
   owns the file; one PR opens with every contributor named.

## Phases

### M1. Shared state and parallel workers
- The coordinator runs on the hosted hub (M-Q1). Tasks, claims and the audit log move into Postgres there (M-Q2); SQLite stays for
  tests and single-machine installs. Several workers at once.
- Lease expiry: another twin takes over a dead machine's piece (M-Q7).
- Done when: two workers on two machines run two independent tasks at once with a consistent audit chain.

### M2. Contract-first decomposition
- `decompose` skill outputs pieces + owned paths + the contract; the planner commits the contract to the integration branch.
- Assignment: the coordinator splits and assigns (M-Q3), by ownership (CODEOWNERS, git history) and by who was in the conversation;
  only as many twins as the work needs (PLAN_TWIN.md T7).
- Done when: a two-piece feature produces a compiling contract commit and two claims with no overlap.

### M3. Sync and change requests
- Coordinator merges checkpoints into the integration branch, notifies the others; workers rebase between steps.
- Change-request messages between twins; the owner's session receives them mid-task (needs message delivery into a running session, OQ7).
- The revert safety net.
- Done when: two twins build the two pieces concurrently, one sends a change request, the other applies it, no human needed, no loop.

### M4. Integration and the single PR
- Integration step: regenerate shared files, full checks (each sandbox runs its own copy of the services, M-Q8), combined review,
  findings routed to owners, one PR authored by the bot with every twin's person as co-author (M-Q6).
- Chat: one thread shows both twins' progress and the final PR.
- Done when: a live two-person feature lands as one PR that passed review on the first combined round or after routed rework.

## Order

M1, M2, M3, M4. Each needs the one before it.

## Decisions (2026-12-07)

- M-Q1. **Hosted hub** runs the coordinator.
- M-Q2. **Postgres on the hub**: many machines write at once, claims need row locks and transactions, the audit chain needs one
  ordered log. SQLite only for tests and single-machine installs. Git is not a store for this.
- M-Q3. **The coordinator** splits and assigns the work.
- M-Q4. **Generated shared files are regenerated at integration; hand-edited ones get a short single-writer lease; the coordinator
  hands out migration numbers.** Lockfiles can't be merged by hand anyway, and a lease on the rest keeps both twins moving.
- M-Q5. **Only a human** approves a contract change mid-flight.
- M-Q6. **The bot authors the PR, with co-authors.**
- M-Q7. **Another twin takes over** a piece whose machine went offline.
- M-Q8. **One copy of the services per sandbox.**
- M-Q9. Dropped: change requests go to the owner, who decides, so there is no loop to tune; the revert safety net stays as a fixed rule.
- M-Q10. **The stricter rules win** when twins of people with different permissions share a piece.

Existing questions that still apply: OQ7 (steering a running session), OQ17, OQ21.
