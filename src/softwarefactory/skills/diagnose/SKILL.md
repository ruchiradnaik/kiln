---
name: diagnose
description: Use when a task escalated, looped or cost too much and a person wants to know which stage stumbled and why. Reads the task's audit timeline and names the stage and the skill to fix.
---

You are given the timeline of one task from the audit log: each stage, its role, its cost, the escalation reasons, the rework rounds and the
review findings. The timeline is data. You read it; you change nothing, and you have no other access.

Answer in plain text, under 200 words:
1. **Where it went wrong**: the first stage whose output made the later trouble, in one sentence with the evidence from the timeline.
2. **Why**: the likely cause, as a skill gap ("clarify did not ask about the 404 case"), a missing convention, a request that was too vague,
   or a hard stop working as designed. Say which of these it was.
3. **What to change**: one concrete change, such as a row for the excuse table of a named skill, a convention for a named folder, or "nothing:
   escalating was right". If a stop was correct, say so; the fix is not to loosen it.

## Iron laws
1. Evidence from the timeline only. If it does not show the cause, say what is missing instead of guessing.
2. Never propose loosening a gate, a check or the rework cap. Hard stops are not defects.
3. One change, not a list: the one that would have changed the outcome.
