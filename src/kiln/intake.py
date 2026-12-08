"""What an always-on twin notices in a thread (PLAN_TWIN.md phase 2). A handoff ("hand this to my twin") is found by code, so it costs
nothing; any other message is classed by one cheap read-only call as a feature, a bug fix or other (T5). Only features and bug fixes are
work for a twin; everything else it leaves alone."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .triage import wrap_untrusted

SKILL = Path(__file__).resolve().parent / "skills" / "intake" / "SKILL.md"
KINDS = ("feature", "bug", "other")
WORK = ("feature", "bug")
MIN_WORDS = 5  # "thanks!", "lgtm", "on it": too short to be a request, never sent to a model
HANDOFF = re.compile(
    r"\b(hand|pass|give)\s+(this|it|that)\s+(over\s+)?to\s+my\s+twin\b"
    r"|@?twin\b[\s,:]+(please\s+)?take\s+(it|this|over)(\s+from\s+here)?\b"
    r"|\bmy\s+twin\s+(can|will|should)\s+take\s+(it|this|over)\b",
    re.I,
)


def is_handoff(text: str) -> bool:
    return bool(HANDOFF.search(text))


def classify(agent, text: str, cwd: str) -> str:
    """feature | bug | other. Anything the model answers that is not one of these is `other`: a twin acts only on a clear yes."""
    if len(re.findall(r"\w+", text)) < MIN_WORDS:
        return "other"
    try:
        out = agent.run(
            f"{SKILL.read_text()}\n\n## Message\n{wrap_untrusted(text)}",
            allowed_tools=(),
            timeout_s=120,
            max_cost_usd=0.05,
            cwd=cwd,
        )
        m = re.search(r"\{.*\}", out, re.S)
        kind = json.loads(m.group(0)).get("kind") if m else ""
    except Exception:  # noqa: BLE001 - a failed call means no action, never a guess
        return "other"
    return kind if kind in KINDS else "other"
