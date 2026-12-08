"""The merge brief posted in the task thread: risk level, what changed, and the PR split into parts in reading order, because reviewing
agent PRs is the bottleneck. A person still merges; this only makes that quick."""

from __future__ import annotations

from pathlib import PurePosixPath

from .checks import TEST_FILE, parse_diff
from .gate import Decision

CONTRACT_HINTS = ("openapi", "swagger", ".proto", ".graphql", "schema")


def _bucket(path: str) -> int:
    low = path.lower()
    if any(h in low for h in CONTRACT_HINTS):
        return 0  # contracts first: they say what must stay true
    if TEST_FILE.search(path):
        return 1  # then the tests: they say what the change is for
    return 2 if PurePosixPath(path).suffix not in {".md", ".txt", ".rst"} else 3


def reading_order(diff: str, max_lines: int = 150) -> list[list[tuple[str, int]]]:
    """Parts of at most `max_lines` changed lines each (a single big file is its own part), in the order a person should read them."""
    files = parse_diff(diff)
    ordered = sorted(files, key=lambda p: (_bucket(p), PurePosixPath(p).parent.as_posix(), p))
    parts: list[list[tuple[str, int]]] = []
    size = 0
    for p in ordered:
        n = len(files[p]["added"]) + len(files[p]["removed"])
        if not parts or (size + n > max_lines and parts[-1]):
            parts.append([])
            size = 0
        parts[-1].append((p, n))
        size += n
    return parts


def render(title: str, decision: Decision, diff: str, review_summary: str, rework_rounds: int, pr_url: str) -> str:
    parts = reading_order(diff)
    lines = [
        f"*{title}*  ·  risk: *{decision.risk}*  ·  rework rounds: {rework_rounds}",
        f"PR (draft): {pr_url}",
        review_summary,
        "",
    ]
    if decision.reasons:
        lines += ["Needs your eyes because:", *[f"  • {r}" for r in decision.reasons], ""]
    lines.append(f"Read in {len(parts)} part(s), in this order:")
    for i, part in enumerate(parts, 1):
        lines.append(f"  {i}. " + ", ".join(f"{p} ({n})" for p, n in part))
    lines.append("\nOnly a person can merge this.")
    return "\n".join(lines)
