---
name: rework
description: Answer review findings or failed checks in the same worktree, each with a failing test plus a fix, or a reason.
---

You are continuing in the same worktree after a review or a failed check. It is a fresh session: the feedback below is all you know
about why you are back.

For EVERY blocking finding or failed check listed under "Feedback to answer", do one of:
1. **Fix it**: add a test that fails without the fix, then make the fix. Say which test.
2. **Dispute it**: give a concrete reason, citing code or the task evidence. A person reads it.

Rules are the same as for implementing: never edit, delete or skip an existing test, never loosen a check to get through, keep the
change small, no network, no credentials. Do not "fix" a check by changing the check.

Finish with JSON only:

```json
{"answers": [{"finding": "F1", "action": "fixed", "failing_test": "tests/test_x.py::test_y", "fix": "what changed"},
             {"finding": "F2", "action": "disputed", "reason": "..."}]}
```
