"""Metrics on every task, computed from the task records and the audit log: merged without human edits, rework rounds, time from
trigger to PR, escalation rate, cost."""

from __future__ import annotations

from statistics import median

from .audit import AuditLog
from .tasks import State, Task


def compute(tasks: list[Task], audit: AuditLog) -> dict:
    n = len(tasks)
    merged = [t for t in tasks if t.state is State.MERGED]
    cost = sum(r["cost_usd"] for r in audit.read())
    to_pr = [t.pr_opened - t.created for t in tasks if t.pr_opened]
    return {
        "tasks": n,
        "merged": len(merged),
        "merged_without_human_edits": (sum(not t.human_edits for t in merged) / len(merged)) if merged else None,
        "rework_rounds_per_task": (sum(t.rework_rounds for t in tasks) / n) if n else None,
        "median_seconds_trigger_to_pr": median(to_pr) if to_pr else None,
        "escalation_rate": (sum(t.state is State.ESCALATED for t in tasks) / n) if n else None,
        "cost_usd": round(cost, 4),
    }
