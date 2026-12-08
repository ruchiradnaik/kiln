"""Why did this task go the way it did? The audit log already holds every stage; this lays it out for a person, and for the `diagnose`
skill when they want an explanation. Read-only."""

from __future__ import annotations

from datetime import UTC, datetime

from .audit import AuditLog
from .tasks import Task


def timeline(task: Task, audit: AuditLog) -> str:
    rows = [r for r in audit.read() if r["task"] == task.id]
    out = [f"task {task.id} [{task.state.value}] rework={task.rework_rounds} human_edits={task.human_edits}: {task.title}"]
    spent: dict[str, float] = {}
    for r in rows:
        when = datetime.fromtimestamp(r["ts"], UTC).strftime("%H:%M:%S")
        d = r["data"]
        what = {
            "agent.end": f"{d.get('role')} finished, ${r['cost_usd']:.3f}",
            "agent.start": f"{d.get('role')} started",
            "task.state": f"{d.get('frm')} -> {d.get('to')}"
            + (f" ({'; '.join(d['reasons'])[:200]})" if d.get("reasons") else ""),
            "triage.verdict": f"triage: {d.get('kind')} confidence {d.get('confidence')}",
            "review.result": f"review: {d.get('verdict')}, {len(d.get('findings', []))} finding(s)",
        }.get(r["event"], r["event"])
        out.append(f"{when}  {r['actor']['id']:10} {what}")
        if r["event"] == "agent.end":
            spent[d.get("role", "?")] = spent.get(d.get("role", "?"), 0) + r["cost_usd"]
    if spent:
        out.append("cost by role: " + ", ".join(f"{k} ${v:.3f}" for k, v in sorted(spent.items(), key=lambda kv: -kv[1])))
    if task.escalation:
        out.append("escalation: " + " | ".join(task.escalation)[:600])
    return "\n".join(out)
