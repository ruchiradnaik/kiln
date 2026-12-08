"""A release brief from merged tasks: what shipped, which PRs needed a person's edits or many rework rounds (read those first), and what
is still waiting. The tag and the deploy stay with a person; this only writes the notes."""

from __future__ import annotations

from .tasks import State, Task


def notes(tasks: list[Task], since: float = 0.0, cap: int = 3) -> str:
    merged = [t for t in tasks if t.state is State.MERGED and t.updated >= since]
    open_ = [t for t in tasks if t.state in (State.IN_REVIEW, State.READY)]
    lines = [f"## Merged ({len(merged)})"]
    lines += [f"- {t.title} ({t.pr_url or t.id})" for t in merged] or ["- nothing"]
    risky = [t for t in merged if t.human_edits or t.rework_rounds >= cap]
    lines += ["", "## Read these first (a person edited them, or review needed many rounds)"]
    lines += [
        f"- {t.title}: {'edited by a person' if t.human_edits else ''} rework {t.rework_rounds} ({t.pr_url or t.id})"
        for t in risky
    ] or ["- none"]
    lines += ["", f"## Still open ({len(open_)})"] + ([f"- {t.title} [{t.state.value}] {t.pr_url}" for t in open_] or ["- none"])
    return "\n".join(lines)
