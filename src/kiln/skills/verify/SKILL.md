---
name: verify
description: Use before reporting any work as done, fixed or passing. No completion claim without fresh evidence from a command you ran in this session.
---

Evidence before claims.

Before you write STATUS: DONE (or say "fixed", "passing", "complete"):
1. Name the command that proves the claim (the focused test, then the full suite, the linter if the repository has one).
2. Run it now, fully. A previous run, or a run before your last edit, is not evidence.
3. Read the whole output and the exit status. Count failures.
4. Only then state the claim, with the command and its result line.

| Claim | Needs | Not enough |
|---|---|---|
| Tests pass | the suite's output: 0 failures | an earlier run, "should pass" |
| Bug fixed | the original symptom's test passes, and failed before | the code changed |
| Regression test is real | it fails with the fix reverted | it passed once |
| Requirements met | each line of the plan checked off | the tests pass |

Words that mean you have not verified: "should", "probably", "seems to", "I'm confident". Report them as DONE_WITH_CONCERNS instead.
Do not trust another agent's success report either: read the diff and run the check yourself.
