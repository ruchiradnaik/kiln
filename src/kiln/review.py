"""The blind reviewer: a fresh session that sees the diff, the evidence and the folder conventions, and nothing of the implementer's
reasoning (build_prompt has no parameter for it). Findings are ranked; the rework protocol answers each blocking finding with a failing
test plus a fix, or a reason, and is validated in code."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .agents import AgentRunner
from .triage import wrap_untrusted

SEVERITIES = ("blocker", "major", "minor", "nit")
BLOCKING = {"blocker", "major"}
SKILLS = Path(__file__).resolve().parent / "codex_skills"  # the reviewer's skill is Codex's: not in the kiln plugin for Claude


class ReviewError(ValueError):
    pass


@dataclass(frozen=True)
class ReviewFinding:
    id: str
    severity: str
    file: str
    summary: str


@dataclass(frozen=True)
class Review:
    verdict: str  # approve | changes | escalate
    findings: tuple[ReviewFinding, ...]

    @property
    def blocking(self) -> list[ReviewFinding]:
        return [f for f in self.findings if f.severity in BLOCKING]


def build_prompt(diff: str, evidence: str, conventions: str = "", skill: str | None = None) -> str:
    """Everything the reviewer gets. No plan, no implementer transcript, no commit message: that is what makes it blind."""
    skill = skill if skill is not None else (SKILLS / "review" / "SKILL.md").read_text()
    return f"{skill}\n\n## Conventions\n{conventions or '(none)'}\n\n## Evidence\n{wrap_untrusted(evidence)}\n\n## Diff\n{wrap_untrusted(diff)}"


def parse_review(raw: str) -> Review:
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        d = json.loads(m.group(0)) if m else None
        verdict = d["verdict"]
        items = [
            ReviewFinding(str(f["id"]), f["severity"], str(f.get("file", "")), str(f["summary"])[:500]) for f in d["findings"]
        ]
        if verdict not in ("approve", "changes", "escalate") or any(f.severity not in SEVERITIES for f in items):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        raise ReviewError("the review answer is not valid") from None
    items.sort(key=lambda f: SEVERITIES.index(f.severity))  # ranked, worst first
    if verdict == "approve" and any(f.severity in BLOCKING for f in items):
        verdict = "changes"  # a downgrade is applied in code: an approval with a blocker in it is not one
    return Review(verdict, tuple(items))


def review(
    agent: AgentRunner, diff: str, evidence: str, conventions: str, cwd: str, *, timeout_s: int = 600, max_cost_usd: float = 1.0
) -> Review:
    raw = agent.run(
        build_prompt(diff, evidence, conventions),
        allowed_tools=("Read", "Grep", "Glob"),
        timeout_s=timeout_s,
        max_cost_usd=max_cost_usd,
        cwd=cwd,
    )
    return parse_review(raw)


def validate_rework(findings: list[ReviewFinding], answers: list[dict]) -> list[str]:
    """Problems with the implementer's answers; empty means every blocking finding is answered by a failing test plus a fix, or a reason."""
    by_id = {str(a.get("finding")): a for a in answers if isinstance(a, dict)}
    out = []
    for f in findings:
        if f.severity not in BLOCKING:
            continue
        a = by_id.get(f.id)
        if a is None:
            out.append(f"{f.id}: not answered")
        elif a.get("action") == "fixed" and not (a.get("failing_test") and a.get("fix")):
            out.append(f"{f.id}: a fix needs a failing test and the fix")
        elif a.get("action") == "disputed" and not str(a.get("reason", "")).strip():
            out.append(f"{f.id}: a dispute needs a reason")
        elif a.get("action") not in ("fixed", "disputed"):
            out.append(f"{f.id}: action must be fixed or disputed")
    return out
