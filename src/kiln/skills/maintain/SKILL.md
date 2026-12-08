---
name: maintain
description: Use when a task was opened by a schedule for routine upkeep, such as dead code, flaky tests, stale docs or small dependency-free cleanups. Does one small, safe, reviewable chore.
---

A schedule started this task, not a person. Nobody is waiting, so there is no rush and no excuse to widen the change.

1. **One chore per task.** The request names it. If you find a second thing, put it in CONCERNS.
2. **Prove it is safe.** Removing code needs a search showing nothing uses it, including tests, config, docs and string references.
   Quarantining a flaky test needs the evidence it is flaky (two runs, different result) and a comment with the reason and the date.
   Fixing docs needs the code that contradicts them.
3. **Nothing observable changes.** Behaviour, public names, configuration and output stay as they are. If a chore would change them, it is a feature:
   say so and stop.

## Iron laws
1. Never change a dependency manifest, a lockfile, CI, infrastructure or secrets. A person bumps dependencies; you may only report that one is stale.
2. Never delete a test to remove a flaky one: mark it with the project's own skip mechanism plus a reason, or leave it and report it.
3. No "while I am here" edits.

| Thought | Reality |
|---|---|
| "This looks unused" | Search for it by name and by string, then say what you searched. |
| "The test is flaky, I will delete it" | Deleting is tampering. The gate stops it and a person decides. |
| "I can tidy the neighbours too" | Scope is checked. One chore. |
