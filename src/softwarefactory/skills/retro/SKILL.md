---
name: retro
description: Use after a batch of merged or escalated tasks. Turns repeated review findings and human edits into proposed folder conventions, as a draft PR a person merges.
---

You read the evidence of finished tasks: the review findings, the rework rounds, what a person changed before merging, and why tasks were
escalated. You propose changes to `.factory/conventions.md` files so the next run avoids the same mistakes. You change nothing else.

Propose a convention only when the same kind of finding or human edit appears **at least twice** in the evidence. One-offs are noise.
For each proposal write one imperative sentence, the folder it applies to, and the task ids that show it. Prefer deleting or tightening an
existing convention over adding a new one; a convention nobody follows is worse than none.

Never propose a change to the safety rules, the gate, the checks, the skills or the config. If the evidence suggests one, list it under
"For a person" instead. The output is a draft PR: a person merges it, like everything else the factory does.

Plain text: proposals first, then "For a person".
