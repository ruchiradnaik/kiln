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
| Clarify (features only) | `clarify` | `pipeline.run`: anything but `none` escalates the questions to the thread |
| Design | `plan` | `pipeline.run` |
| Build | `implement` + `verify` (+ `debug` for bugs) | `pipeline.stage_skills`, `checks.py`, red-to-green |
| Rework | `rework` + `verify` | `review.validate_rework` |
| Review | `review` | `review.py` (blind) |
| Learn | `retro` | **not wired**: needs a scheduler (below) |

## How to automate the rest of the SDLC (roadmap, in order of value)

Each item is a skill plus a code gate; none is built yet. The pattern is always: the skill produces a proposal, code checks it, a human
approves the irreversible step.

1. **`spec` (brainstorming, for projects).** A larger request becomes a one-page design in the thread (problem, options with a
   recommendation, out of scope), approved by a person with a reaction before `plan` runs. Today `clarify` covers the small case.
2. **`decompose`.** A plan with more than N tasks is split into independent tasks that each get their own worktree and file claim
   (`claims.py` already prevents overlap), so independent tasks run in parallel. This is superpowers' `dispatching-parallel-agents`, with
   our claims as the safety.
3. **`test-first` bench.** Turn `TriageBench` into a bench for every skill: a set of recorded requests with the expected escalation
   or verdict, run in CI against a recorded model run. This is how a skill change gets a test (below).
4. **`incident`** (the log watcher already produces `incident_trigger`): `triage → debug → implement`, always a draft PR, never an
   auto-fix on production paths.
5. **`maintain`**: scheduled tasks as ordinary triggers with the same gate: dependency bumps (manifests are a hard stop, so a person
   merges), flaky-test quarantine, dead-code removal, doc drift against code.
6. **`release`**: a merge brief for the release PR (changelog from merged briefs, risk roll-up). The tag and deploy stay with a person.
7. **`retro` on a schedule**: weekly, reads the audit log and review findings, proposes `.factory/conventions.md` changes as a draft PR.
   This closes the loop: repeated review findings become conventions the next implementer reads (`knowledge.py`).
8. **`diagnose-factory`** (superpowers' `diagnosing-superpowers`): when a task escalated or looped, a skill reads the audit log for it
   and reports which stage stumbled and why, so skill fixes are driven by evidence, not impressions.

## Testing a skill (writing-skills, adapted)

A skill is behaviour, so it gets a failing test first:
1. Write the scenario that fails without the change (a request that should escalate but did not; a diff the reviewer should have blocked).
2. Record what the model did wrong, in its own words: those excuses go in the skill's rationalization table.
3. Change the skill; the scenario must now pass. Loopholes found later become new rows.
4. `tests/test_skills.py` keeps structure honest (frontmatter, "Use when…", every stage has a skill and a sandbox role, the index lists
   every skill). Behavioural scenarios need a model and live in the bench (item 3 above), not in the unit suite.
