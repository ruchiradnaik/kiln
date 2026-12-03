---
name: debug
description: Use when the task is a bug, a failing test or an incident, before proposing any fix. Finds the root cause first and proves it with a failing test.
---

No fix without a root cause. A fix that treats a symptom is a failed fix, however green the suite is.

1. **Read the evidence**: the whole error, stack trace, line numbers, the request that triggered it. Do not skip past warnings.
2. **Reproduce**: write a test that triggers it. If you cannot reproduce it, say so and report NEEDS_CONTEXT; never fix what you
   cannot trigger.
3. **Trace back**: follow the bad value up the call chain to where it first went wrong. Fix there, not where it surfaced. Compare with
   similar code that works; list every difference.
4. **One hypothesis at a time**: state it ("X is wrong because Y"), change one thing, run the test. Do not stack fixes.
5. **The test is the proof**: it must fail on the unfixed code and pass on the fixed code. Code runs that red-to-green check for you;
   a test that passes without your change fails the task.

Three failed hypotheses in a row mean the model of the system is wrong: stop and report BLOCKED with what you ruled out, so a person or a
fresh session starts from facts. Never "fix" it by catching and swallowing the error, adding a retry, or a sleep.

Also fix the class when it is cheap: validate at the boundary where the bad value entered, if that is inside this task's scope.
