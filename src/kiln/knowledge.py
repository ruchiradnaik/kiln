"""The knowledge layer, first cut: per-folder conventions stored where the implementer and the reviewer both read them. A folder's
`.kiln/conventions.md` applies to everything under it; deeper folders add to shallower ones. The code index, past PRs and chat
decisions are the next step (OPEN_QUESTIONS.md)."""

from __future__ import annotations

from pathlib import Path

NAME = ".kiln/conventions.md"
OLD_NAME = ".factory/conventions.md"  # from before the rename: still read when a folder has no .kiln/ one


def conventions_for(repo: str | Path, files: list[str]) -> str:
    repo = Path(repo).resolve()
    seen: dict[Path, str] = {}
    for f in files:
        d = (repo / f).parent
        while True:
            c = d / NAME if (d / NAME).is_file() else d / OLD_NAME
            if c.is_file() and c not in seen:
                seen[c] = c.read_text().strip()
            if d == repo or repo not in d.parents:
                break
            d = d.parent
    return "\n\n".join(
        f"### {p.parent.parent.relative_to(repo) or '.'}\n{t}" for p, t in sorted(seen.items(), key=lambda kv: len(kv[0].parts))
    )
