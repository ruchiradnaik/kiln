"""A twin's persona: how its person talks, delegates, pushes back and decides, distilled from their meeting transcripts and chat messages.
It runs on the person's own device (PLAN_TWIN.md T3): the raw lines are read in memory, distilled, and dropped; only the profile is kept,
in a 0600 file in that device's state directory. The profile holds no raw quotes (code removes any item that repeats eight words of the
source), and it reaches a twin's prompt per task only.

Readers: a WebVTT export (Teams, Google Meet), a `Name: text` transcript (Slack huddle notes and most others), and the factory's own
thread logs (`<state>/threads/*.jsonl`). shortcut: transcripts are read from files the person exports into `<state>/transcripts/<person>/`;
fetching them from the Teams, Meet and Slack APIs is not built."""

from __future__ import annotations

import json
import os
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from .triage import wrap_untrusted

SKILL = Path(__file__).resolve().parent / "skills" / "persona" / "SKILL.md"
MAX_LINES = 400  # the most recent lines a distillation reads
QUOTE_WORDS = 8  # an item that repeats this many consecutive source words is a quote and is dropped
VTT_VOICE = re.compile(r"^<v\s+([^>]+)>(.*?)(?:</v>)?$")
NAMED = re.compile(r"^\s*\[?([^\]:]{1,60})\]?:\s+(.+)$")


@dataclass(frozen=True)
class Persona:
    tone: str = ""
    delegation: str = ""
    pushback: tuple[str, ...] = ()
    decisions: tuple[str, ...] = ()

    def prompt(self) -> str:
        if not any((self.tone, self.delegation, self.pushback, self.decisions)):
            return ""
        return (
            f"Tone: {self.tone or '-'}\nHow they delegate: {self.delegation or '-'}\n"
            f"What they push back on: {'; '.join(self.pushback) or '-'}\nRecurring decisions: {'; '.join(self.decisions) or '-'}"
        )


def _is(person: str, speaker: str) -> bool:
    a, b = person.strip().lower(), speaker.strip().lower()
    return a == b or a.split("@")[0] == b.split("@")[0] or b.startswith(a.split("@")[0] + " ")


def lines_by(person: str, text: str) -> list[str]:
    """The lines `person` said in one transcript: WebVTT voice tags or `Name: text` lines. Everything else is dropped."""
    out = []
    for ln in text.splitlines():
        m = VTT_VOICE.match(ln.strip()) or NAMED.match(ln)
        if m and _is(person, m.group(1)) and m.group(2).strip():
            out.append(m.group(2).strip())
    return out


def read_sources(person: str, transcripts: Path, threads: Path) -> list[str]:
    """What the person said, newest last: their transcript exports, then their messages in the factory's thread logs."""
    out: list[str] = []
    for f in sorted(transcripts.glob("*"), key=lambda p: p.stat().st_mtime) if transcripts.is_dir() else []:
        if f.is_file():
            out += lines_by(person, f.read_text(errors="replace"))
    for f in sorted(threads.glob("*.jsonl")) if threads.is_dir() else []:
        for row in f.read_text(errors="replace").splitlines():
            try:
                r = json.loads(row)
            except ValueError:
                continue
            if not r.get("bot") and _is(person, str(r.get("user", ""))) and str(r.get("text", "")).strip():
                out.append(str(r["text"]).strip())
    return out[-MAX_LINES:]


def _grams(text: str) -> set[tuple[str, ...]]:
    w = re.findall(r"\w+", text.lower())
    return {tuple(w[i : i + QUOTE_WORDS]) for i in range(len(w) - QUOTE_WORDS + 1)}


def strip_quotes(p: Persona, raw: list[str]) -> Persona:
    """Drop every item that repeats QUOTE_WORDS consecutive words of the source: the profile describes, it never quotes."""
    seen: set[tuple[str, ...]] = set()
    for ln in raw:
        seen |= _grams(ln)

    def ok(s: str) -> bool:
        return not (_grams(s) & seen)

    return Persona(
        p.tone if ok(p.tone) else "",
        p.delegation if ok(p.delegation) else "",
        tuple(x for x in p.pushback if ok(x)),
        tuple(x for x in p.decisions if ok(x)),
    )


def parse(raw: str) -> Persona:
    m = re.search(r"\{.*\}", raw, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
        return Persona(
            str(d.get("tone", ""))[:300],
            str(d.get("delegation", ""))[:300],
            tuple(str(x)[:200] for x in d.get("pushback", [])[:8]),
            tuple(str(x)[:200] for x in d.get("decisions", [])[:8]),
        )
    except (ValueError, TypeError, AttributeError):
        raise ValueError("the persona answer is not valid JSON") from None


def distil(agent, person: str, raw: list[str], cwd: str) -> Persona:
    """One read-only agent call turns the raw lines into a profile; code then removes anything that quotes them."""
    if not raw:
        return Persona()
    prompt = f"{SKILL.read_text()}\n\n## Person\n{person}\n\n## What they said\n{wrap_untrusted(chr(10).join(raw))}"
    out = agent.run(prompt, allowed_tools=(), timeout_s=600, max_cost_usd=0.5, cwd=cwd)
    return strip_quotes(parse(out), raw)


class PersonaStore:
    """One 0600 file per person on this device. Never sent to the hub: a twin's prompt reads it per task."""

    def __init__(self, root: str | Path):
        self.root = Path(root)

    def _path(self, person: str) -> Path:
        return self.root / (re.sub(r"[^\w.@-]", "_", person) + ".json")

    def get(self, person: str) -> Persona:
        try:
            d = json.loads(self._path(person).read_text())
            return Persona(d["tone"], d["delegation"], tuple(d["pushback"]), tuple(d["decisions"]))
        except (FileNotFoundError, ValueError, KeyError, TypeError):
            return Persona()

    def save(self, person: str, p: Persona) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        path = self._path(person)
        fd = os.open(path.with_suffix(".tmp"), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as f:
            json.dump(asdict(p), f)
        os.replace(path.with_suffix(".tmp"), path)

    def delete(self, person: str) -> None:
        self._path(person).unlink(missing_ok=True)


def refresh(agent, person: str, state_dir: Path, cwd: str) -> Persona:
    """Read, distil, keep the profile, forget the raw lines. Run weekly with the retro, and on demand."""
    raw = read_sources(person, state_dir / "transcripts" / re.sub(r"[^\w.@-]", "_", person), state_dir / "threads")
    p = distil(agent, person, raw, cwd)
    PersonaStore(state_dir / "personas").save(person, p)
    return p
