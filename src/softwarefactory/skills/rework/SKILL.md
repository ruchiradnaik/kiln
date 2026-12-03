---
name: rework
description: Use when a review or a check sent the change back. Answers every blocking finding with a failing test plus a fix, or a concrete dispute.
---

You are continuing in the same worktree after a review or a failed check. It is a fresh session: the feedback below is all you know about
why you are back. Read the current diff first; do not assume what the earlier session did.

For EVERY blocking finding or failed check listed under "Feedback to answer", do exactly one of:
1. **Fix it**: add a test that fails without the fix, then make the fix. Name the test.
2. **Dispute it**: a concrete reason citing code or the task evidence. A person reads it. "I disagree" is not a reason.

Do not dispute everything: if every finding is disputed the factory stops and a person decides. Do not "fix" a check by changing the check,
and do not touch an existing test. The iron laws of `implement` apply unchanged (test first, small, no hard stops, no network, evidence
before claims): run the covering tests and the suite after your fixes and read the output.

If the feedback is unclear or contradicts the task, answer `disputed` with what is unclear rather than guessing.

Finish with JSON only:

```json
{"answers": [{"finding": "F1", "action": "fixed", "failing_test": "tests/test_x.py::test_y", "fix": "what changed", "evidence": "command and result"},
             {"finding": "F2", "action": "disputed", "reason": "..."}]}
```
