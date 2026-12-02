# Skills: what we took from obra/superpowers, and the plan to automate the whole SDLC

Research source: [obra/superpowers](https://github.com/obra/superpowers) (skills read: using-superpowers, brainstorming, writing-plans,
subagent-driven-development and its prompts/references, test-driven-development, systematic-debugging, verification-before-completion,
requesting/receiving-code-review, finishing-a-development-branch, writing-skills).

## What makes superpowers work (and what it means here)

| Idea in superpowers | Why it works | In the factory |
|---|---|---|
| **A lifecycle of small skills**, each owning one stage (brainstorm → worktree → plan → build → review → finish) | One job per skill; the output of one is the input of the next | `triage → clarify → plan → implement → review → rework`, plus `retro`; code moves tasks between stages, so a skill can never skip one |
| **Iron laws + rationalization tables** ("no code without a failing test", "evidence before claims", "no fix without root cause") | Models talk themselves out of rules; naming the excuse closes it | Every skill has a numbered law list and a "thought → reality" table. Each law that matters is *also* a code check (tampering, red-to-green, scope), so the table is the first line and code is the last |
| **Fresh subagent per task**, never inheriting history | Focused context; no drift | Already the rule: every agent call is a new audited session (SAFETY rule 3) |
| **Status contract** from the implementer: DONE / DONE_WITH_CONCERNS / NEEDS_CONTEXT / BLOCKED, "stopping is never penalised" | Stops confident guessing | `implement` ends with a `STATUS:` block; `pipeline.py` escalates on NEEDS_CONTEXT or BLOCKED with the question in the chat thread |
| **Do not trust the report**: the reviewer verifies claims against the diff; two passes (spec, then quality) | Authors grade their own work generously | `review` is blind (no plan, no report) and two-pass; findings are ranked and capped |
| **Fix loop with a hard cap** (5 rounds, then adjudicate) and "every finding answered" | Loops must end | Same: `max_rework_rounds ≤ 5`, every finding needs a failing test or a reason, disputing all of them escalates |
| **Verification before completion** | "Should pass" is the commonest lie | `verify` is injected into every build session; code re-runs the checks anyway |
| **Skills about skills** (`writing-skills`: write the failing pressure scenario first, then the skill) | Skills are code; untested prose rots | "Testing a skill" below, and `tests/test_skills.py` lints structure and wiring |
| **Rulings, not stalls**: decide, record, keep going | A parked session costs a day | Adopted only below the hard stops. superpowers lets the controller rule on almost anything; the factory cannot: payments, authentication, infrastructure, contracts, test edits and merging are escalated by code, never ruled on by an agent |

What we deliberately did **not** copy: "if there is a 1% chance a skill applies, you must invoke it" (the orchestrator picks the skill per
stage, so no discovery step is needed); the human-in-the-terminal brainstorming dialogue (the factory's humans are in chat, bounded to
3 questions); letting the controller merge or push (a human merges, always).

## The lifecycle today

| Stage | Skill | Wired in code |
|---|---|---|
| Intake | `triage` | `triage.py`, `gate.py` |
| Talk it through (opt-in) | `twin` | `service.py`: capped thread, one `PROPOSAL:`, builds only on the person's `go` |
| Clarify (features only) | `clarify` | `pipeline.run`: anything but `none` escalates the questions; the person's reply resumes the task |
| Spec (large features) | `spec` | `pipeline.run`: a feature touching `spec_min_paths` paths posts a one-page design; `go` approves it |
| Split (after an approved spec) | `decompose` | `pipeline._decompose`: independent subtasks; code refuses overlapping paths |
| Design | `plan` | `pipeline.run` |
| Build | `implement` + `verify` (+ `debug` for bugs) | `pipeline.stage_skills`, `checks.py`, red-to-green |
| Rework | `rework` + `verify` | `review.validate_rework` |
| Review | `review` | `review.py` (blind) |
| Incident | `incident` (+ `debug`) | `stage_skills`: added to triage and every build session of an incident trigger |
| Upkeep | `maintain` | `schedule.py`: a `[[schedule]]` entry is an ordinary trigger through the same gate |
| Learn | `retro` | `schedule.py`: weekly, with `retro_evidence` (findings, rework, human edits, escalations); a draft PR |
| Diagnose | `diagnose` | `factory diagnose <task> [--explain]`: the audit timeline, then the skill |

## The SDLC roadmap, and where each item stands

Each item is a skill plus a code gate: the skill produces a proposal, code checks it, a human approves the irreversible step.

| # | Item | Status |
|---|---|---|
| 1 | `spec` | Built and wired (`pipeline.run`, approved with `go` in chat). Tested with scripted agents only |
| 2 | `decompose` | Built and wired; subtasks run one after another, not in parallel (Q23); overlap check is code |
| 3 | The bench | Built for triage and the path gate (`factory bench`, `bench/*.json`, run in the test suite). The recorded answers are synthetic; `--live` runs the real skill. Benches for the other skills are not built |
| 4 | `incident` | Skill and wiring built. The log watcher that raises incidents is not (Q24) |
| 5 | `maintain` | Skill and the scheduler built. No dependency bumps: manifests are caught by a check, so a person does those |
| 6 | `release` | Built as code only (`factory release`: merged tasks, what to read first, what is open). No skill: nothing in it needs a model. The tag and deploy stay with a person |
| 7 | `retro` on a schedule | Built (`[[schedule]] name = "retro"`). Turns repeated findings into convention proposals as a draft PR |
| 8 | `diagnose` | Built (`factory diagnose`). A person decides what to change |

None of these has run against a real model yet: the unit tests prove the wiring and the gates, not the skills' quality.

## Testing a skill (writing-skills, adapted)

A skill is behaviour, so it gets a failing test first:
1. Write the scenario that fails without the change (a request that should escalate but did not; a diff the reviewer should have blocked).
2. Record what the model did wrong, in its own words: those excuses go in the skill's rationalization table.
3. Change the skill; the scenario must now pass. Loopholes found later become new rows.
4. `tests/test_skills.py` keeps structure honest (frontmatter, "Use when…", every stage has a skill and a sandbox role, the index lists
   every skill). Behavioural scenarios need a model and live in the bench (item 3 above, `--live`), not in the unit suite.
