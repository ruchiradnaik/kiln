"""Scheduled work: upkeep (`maintain`) and the weekly `retro`, as ordinary triggers from the factory's own identity. They go through the same
triage, gate, checks and review as a person's request; dependency manifests, CI and infrastructure are still hard stops, so a person
merges anything that matters. A schedule is due when its last task is older than `every_hours`."""

from __future__ import annotations

from .actors import FACTORY
from .audit import AuditLog
from .config import Schedule
from .tasks import Task
from .triggers import Trigger


def due(schedules: tuple[Schedule, ...], tasks: list[Task], now: float) -> list[Schedule]:
    out = []
    for s in schedules:
        last = max((t.created for t in tasks if t.trigger["key"].startswith(f"schedule:{s.name}:")), default=0.0)
        if now - last >= s.every_hours * 3600:
            out.append(s)
    return out


def trigger_for(s: Schedule, now: float, evidence: str = "") -> Trigger:
    text = s.request + (f"\n\nEvidence:\n{evidence}" if evidence else "")
    return Trigger("schedule", f"schedule:{s.name}:{int(now)}", text, FACTORY, "", s.repo)


def retro_evidence(tasks: list[Task], audit: AuditLog, limit: int = 30) -> str:
    """What the weekly retro reads: for each recent task, how it ended, its rework rounds, why it escalated, whether a person edited it,
    and what the reviewer found. The retro skill proposes a convention only for a pattern that shows up at least twice."""
    findings: dict[str, list[str]] = {}
    for r in audit.read():
        if r["event"] == "review.result":
            findings.setdefault(r["task"], []).extend(
                f"{f['severity']} {f['file']}: {f['summary']}" for f in r["data"].get("findings", [])
            )
    rows = []
    for t in tasks[-limit:]:
        rows.append(
            f"- {t.id} [{t.state.value}] rework={t.rework_rounds} human_edits={t.human_edits} {t.title}\n"
            + (f"  escalated: {'; '.join(t.escalation)[:300]}\n" if t.escalation else "")
            + "".join(f"  finding: {f[:200]}\n" for f in findings.get(t.id, [])[:5])
        )
    return "".join(rows) or "(no tasks yet)"
