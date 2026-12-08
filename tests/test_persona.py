"""The persona: read on the person's device, distilled, never quoted, kept only as a 0600 profile, and used in the twin's prompt."""

import json
import os
import stat
from types import SimpleNamespace

from test_service import pipe, rig  # noqa: F401 - the fixture

from kiln import persona, wiring
from kiln.agents import FakeAgent
from kiln.twins import TwinProfile, TwinStore

VTT = """WEBVTT

00:00:01.000 --> 00:00:04.000
<v Ruchir Adnaik>Let's not add a dependency for this, write the ten lines.</v>

00:00:05.000 --> 00:00:07.000
<v Sam>Agreed.</v>
"""


def test_only_the_persons_own_lines_are_read_from_transcripts_and_thread_logs(tmp_path):
    (tmp_path / "tr").mkdir()
    (tmp_path / "tr" / "standup.vtt").write_text(VTT)
    (tmp_path / "tr" / "huddle.txt").write_text("ruchir: ship it behind a flag\nsam: ok\n")
    (tmp_path / "th").mkdir()
    (tmp_path / "th" / "C1-t1.jsonl").write_text(
        json.dumps({"user": "ruchir@x.com", "text": "tests first", "bot": False})
        + "\n"
        + json.dumps({"user": "ruchir", "text": "[twin of ruchir] hi", "bot": True})
        + "\n"
    )
    lines = persona.read_sources("ruchir", tmp_path / "tr", tmp_path / "th")
    assert set(lines) == {"Let's not add a dependency for this, write the ten lines.", "ship it behind a flag", "tests first"}


def test_a_distilled_profile_never_keeps_a_quote_of_the_source():
    raw = ["Let's not add a dependency for this, write the ten lines ourselves please."]
    answer = json.dumps(
        {
            "tone": "Direct and brief.",
            "delegation": "Hands small tasks over with a one-line goal.",
            "pushback": ["new dependencies", "not add a dependency for this, write the ten lines ourselves"],
            "decisions": ["prefers flags for risky changes"],
        }
    )
    p = persona.distil(FakeAgent(answer), "ruchir", raw, ".")
    assert p.pushback == ("new dependencies",) and p.tone == "Direct and brief."
    assert persona.distil(FakeAgent(), "ruchir", [], ".") == persona.Persona()  # nothing to read: no agent call, empty profile


def test_the_profile_is_a_private_file_and_raw_input_is_not_kept(tmp_path):
    (tmp_path / "transcripts" / "ruchir").mkdir(parents=True)
    (tmp_path / "transcripts" / "ruchir" / "m.txt").write_text("ruchir: keep it small\n")
    p = persona.refresh(FakeAgent('{"tone": "terse"}'), "ruchir", tmp_path, ".")
    f = tmp_path / "personas" / "ruchir.json"
    assert p.tone == "terse" and (os.name == "nt" or stat.S_IMODE(f.stat().st_mode) == 0o600)  # Windows has no POSIX modes
    assert "keep it small" not in f.read_text()
    assert persona.PersonaStore(tmp_path / "personas").get("ruchir") == p


def test_the_twin_prompt_carries_the_persona_and_the_twin_store_never_saves_it(rig, deps):  # noqa: F811
    r = rig("PROPOSAL: do it")
    pipe(deps)
    persona.PersonaStore(deps.cfg.state_dir / "personas").save("ruchir", persona.Persona("dry humour", "one-line goals"))
    r.say("@kiln twin on")
    assert r.say("@kiln build x").startswith("[twin of ruchir]")
    assert "dry humour" in r.twin.calls[0]["prompt"] and "one-line goals" in r.twin.calls[0]["prompt"]
    r.twins.opt_in(TwinProfile("sam", persona="secret style"))
    assert "secret style" not in (r.twins.root / "sam.json").read_text()
    r.say("@kiln twin off")
    assert persona.PersonaStore(deps.cfg.state_dir / "personas").get("ruchir") == persona.Persona()  # off deletes the persona too


def test_the_weekly_retro_refreshes_every_consenting_twins_persona(deps):
    TwinStore(deps.cfg.state_dir / "twins").opt_in(TwinProfile("ruchir"))
    seen = []
    c = deps.cfg.__class__(**{**deps.cfg.__dict__, "schedules": (wiring.config.Schedule("retro", 168, "retro"),)})
    started = []
    out = wiring.tick(
        c,
        SimpleNamespace(ops=lambda n: ""),
        deps.store,
        deps.audit,
        lambda name: SimpleNamespace(start=started.append),
        now=lambda: 2_000_000.0,
        run=lambda a, cwd: (1, ""),
        personas=lambda cfg: seen.append(cfg) or ["persona refreshed: ruchir"],
    )
    assert out == ["started schedule retro", "persona refreshed: ruchir"] and len(seen) == 1
    assert wiring.refresh_personas(c, FakeAgent('{"tone": "t"}')) == ["persona refreshed: ruchir"]
