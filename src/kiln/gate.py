"""The deterministic gate: hard escalation rules that run in code after triage and again on the finished diff. A triage verdict can add
reasons but can never remove one, and the operator's extra globs only add to the built-ins (SAFETY.md rules 2, 3 and 6)."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from fnmatch import fnmatch

# (code, path globs, diff-content regex). `**/x` also matches a top-level x.
PAYMENT = (
    "payment",
    ["*payment*", "*billing*", "*invoice*", "*checkout*", "*stripe*", "*refund*"],
    r"\b(stripe|charge|refund|payout|invoice|card_number|iban)\b",
)
INFRA = (
    "infra",
    [
        "infra/*",
        "terraform/*",
        "*.tf",
        "*.tfvars",
        "k8s/*",
        "helm/*",
        "*Dockerfile*",
        "*Containerfile*",
        "docker-compose*",
        ".github/*",
        "*.service",
    ],
    r"",
)
CONTRACT = ("contract", ["*openapi*", "*swagger*", "*.proto", "*schema.graphql", "*.graphql"], r"")
PROTECTED = (
    "protected",
    ["*.env", "*.env.*", "*secrets*", "CODEOWNERS", ".github/CODEOWNERS", "kiln.toml", "factory.toml", "*.pem", "*.key"],
    r"",
)
HIGH_RISK = (
    "high-risk",
    ["*auth*", "*session*", "*login*", "*password*", "*token*", "*crypto*", "*permission*", "*middleware*"],
    r"\b(jwt|set_cookie|session_id|password_hash|csrf)\b",
)
RULES = (PAYMENT, INFRA, CONTRACT, PROTECTED, HIGH_RISK)
# Triage classes that a person decides, whatever the files look like.
HUMAN_CLASSES = {"infra": "infra", "design": "design", "contract": "contract"}


@dataclass(frozen=True)
class Decision:
    escalate: bool
    reasons: tuple[str, ...] = ()
    risk: str = "low"  # low | medium | high


@dataclass
class Gate:
    extra_protected: tuple[str, ...] = ()
    _compiled: list = field(default_factory=list, repr=False)

    def __post_init__(self):
        self._compiled = [(c, g, re.compile(rx, re.I) if rx else None) for c, g, rx in RULES]

    def evaluate(self, files: list[str], diff: str = "", triage_class: str = "") -> Decision:
        reasons: list[str] = []
        added = "\n".join(ln[1:] for ln in diff.splitlines() if ln.startswith("+") and not ln.startswith("+++"))
        for f in files:
            low = f.lower()
            for code, globs, _ in self._compiled:
                hit = next((g for g in globs if fnmatch(low, g.lower()) or fnmatch("/" + low, "*/" + g.lower())), None)
                if hit:
                    reasons.append(f"{code}: {f}")
            for g in self.extra_protected:
                if fnmatch(f, g):
                    reasons.append(f"protected: {f}")
        for code, _, rx in self._compiled:
            if rx and (m := rx.search(added)):
                reasons.append(f"{code}: the diff mentions {m.group(0)!r}")
        if triage_class in HUMAN_CLASSES:
            reasons.append(f"{HUMAN_CLASSES[triage_class]}: triage classed this as a decision for a person")
        reasons = list(dict.fromkeys(reasons))
        high = any(r.split(":")[0] in {"payment", "infra", "contract", "high-risk"} for r in reasons)
        return Decision(bool(reasons), tuple(reasons), "high" if high else "medium" if reasons else "low")


def combine(*decisions: Decision) -> Decision:
    """Escalation is sticky: the union of every reason, the highest risk. Nothing downstream can lower it."""
    order = {"low": 0, "medium": 1, "high": 2}
    reasons = tuple(dict.fromkeys(r for d in decisions for r in d.reasons))
    return Decision(any(d.escalate for d in decisions), reasons, max((d.risk for d in decisions), key=order.get, default="low"))
