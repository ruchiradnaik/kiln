"""Routing, config, schedules, the retro evidence, release notes, diagnose, the bench, and the twin store."""

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_pipeline import agents, run

from softwarefactory import bench, config, diagnose, release, repos, schedule, wiring
from softwarefactory.actors import FACTORY
from softwarefactory.agents import FakeAgent
from softwarefactory.pipeline import stage_skills
from softwarefactory.tasks import State
from softwarefactory.triggers import Trigger, parse_command
from softwarefactory.twins import TwinProfile, TwinStore


def cfg_two(tmp_path, **extra):
    (tmp_path / "factory.toml").write_text(
        'triggerers = ["a"]\n'
        + "".join(f"{k} = {v}\n" for k, v in extra.items())
        + '[repos.api]\npath = "api"\ndescription = "users API"\n[repos.web]\npath = "web"\nbase_branch = "trunk"\ntest_command = ["npm", "test"]\n'
    )
    return config.load(tmp_path / "factory.toml")


def test_routing_names_a_repo_only_when_the_request_makes_it_clear(tmp_path):
    c = cfg_two(tmp_path)
    assert repos.route("fix the 500 in api", c) == "api" and repos.route("repo:web fix it", c) == "web"
    assert repos.route("fix the users endpoint", c) is None  # no name: ask, do not guess
    assert repos.route("api and web both", c) is None and repos.route("repo:nope", c) is None
    assert repos.route("anything", config.Config(tmp_path, tmp_path)) == "default"  # one repo: no question
    assert "api: users API" in repos.question(c)


def test_a_repo_config_carries_its_own_branch_and_commands_and_shares_the_safety_settings(tmp_path):
    c = cfg_two(tmp_path, max_rework_rounds=2)
    w = c.for_repo("web")
    assert w.base_branch == "trunk" and w.test_command == ("npm", "test") and w.repo == (tmp_path / "web").resolve()
    assert w.triggerers == c.triggerers and w.max_rework_rounds == 2 and c.for_repo("") is c
    (tmp_path / "bad.toml").write_text('repo = "r"\nreviewer_agent = "gpt"\n')
    with pytest.raises(config.ConfigError, match="reviewer_agent"):
        config.load(tmp_path / "bad.toml")
    (tmp_path / "ok.toml").write_text(
        'repo = "r"\nreviewer_agent = "codex"\nreviewer_model = "gpt-5"\n[[schedule]]\nname = "retro"\nevery_hours = 168\nrequest = "x"\n'
    )
    ok = config.load(tmp_path / "ok.toml")
    assert ok.reviewer_agent == "codex" and ok.schedules[0].name == "retro" and ok.chat_platform == "gchat"


def test_commands_are_parsed_from_a_mention():
    assert parse_command("@factory build a retry") == ("build", "a retry") and parse_command("<@factory> go") == ("go", "")
    assert parse_command("@factory twin on") == ("twin", "on") and parse_command("@factory yes.") == ("go", "")
    assert parse_command("@factory A, the 404 one") == ("say", "A, the 404 one") and parse_command("@factory repo:api") == (
        "say",
        "repo:api",
    )
    assert (
        parse_command("hello") is None
        and parse_command("@factory") is None
        and parse_command("@factory yes but only in tests")[0] == "say"
    )


def test_twin_profiles_are_kept_only_with_consent_and_vanish_when_turned_off(tmp_path):
    s = TwinStore(tmp_path)
    assert s.get("ana") is None
    s.opt_in(TwinProfile("ana", owns=("app/*",), conventions=("small PRs",)))
    got = s.get("ana")
    assert got.consent and got.owns == ("app/*",) and got.conventions == ("small PRs",)
    assert s.opt_out("ana") and s.get("ana") is None and not s.opt_out("ana")


def test_incidents_and_schedules_bring_their_own_skills_to_the_build():
    assert "never a hotfix" not in stage_skills("implement", "bug") and "Never touch deployment" in stage_skills(
        "implement", "bug", "incident"
    )
    assert "Never touch deployment" in stage_skills("triage", source="incident") and "Never touch deployment" not in stage_skills(
        "review", source="incident"
    )
    assert "One chore per task" in stage_skills("implement", "feature", "schedule", "schedule:dead-code:1")
    retro = stage_skills("implement", "feature", "schedule", "schedule:retro:1")
    assert "at least twice" in retro and "One chore per task" not in retro


def test_an_incident_runs_under_the_incident_skill_and_still_ends_in_a_draft_pr_for_a_person(deps):
    impl = FakeAgent(lambda cwd: run_impl(cwd))
    ag = agents(implement=impl)
    deps.agents = lambda role: ag[role]
    from softwarefactory.pipeline import Pipeline

    t = Pipeline(deps).start(Trigger("incident", "5xx-users", "500s on GET /users/9", FACTORY))
    assert "Never touch deployment" in impl.calls[0]["prompt"] and t.pr_url and t.state is State.IN_REVIEW


def run_impl(cwd):
    from test_pipeline import IMPL

    return IMPL()(cwd)


def test_a_failed_push_ends_in_an_escalation_not_a_crash_or_a_silent_task(deps):
    class Broken:
        def open_draft_pr(self, task, title, body):
            raise RuntimeError("push failed: denied")

    deps.publisher = Broken()
    t = run(deps, agents())
    assert t.state is State.ESCALATED and "could not open the draft PR" in t.escalation[0] and not t.pr_url


def test_schedules_fire_when_due_and_the_retro_reads_what_actually_happened(deps):
    s = (config.Schedule("retro", 168, "Propose conventions."), config.Schedule("dead-code", 24, "Remove one unused helper."))
    t0 = 1_000_000.0
    assert [x.name for x in schedule.due(s, [], t0)] == ["retro", "dead-code"]
    done = run(
        deps,
        agents(
            review=FakeAgent(
                json.dumps(
                    {
                        "verdict": "changes",
                        "findings": [{"id": "F1", "severity": "minor", "file": "app/users.py", "summary": "name is unclear"}],
                    }
                )
            )
        ),
    )
    ran = Trigger("schedule", "schedule:retro:900000", "x", FACTORY)
    created = deps.store.create(ran, "retro")[0].created
    assert [x.name for x in schedule.due(s, deps.store.all(), created + 3600)] == [
        "dead-code"
    ]  # the retro ran an hour ago, weekly
    ev = schedule.retro_evidence(deps.store.all(), deps.audit)
    assert done.id in ev and "name is unclear" in ev
    trig = schedule.trigger_for(s[0], t0, ev)
    assert (
        trig.source == "schedule"
        and trig.actor == FACTORY
        and trig.key == "schedule:retro:1000000"
        and "name is unclear" in trig.text
    )


def test_the_release_notes_flag_what_to_read_first_and_the_diagnosis_shows_the_stage_that_stumbled(deps):
    ok = deps.store.get(run(deps, agents()).id)
    ok.state, ok.human_edits, ok.updated = State.MERGED, True, 5.0
    deps.store.save(ok)
    notes = release.notes(deps.store.all(), since=0)
    assert "## Merged (1)" in notes and "edited by a person" in notes and ok.title in notes
    assert "Merged (0)" in release.notes(deps.store.all(), since=1e12)
    text = diagnose.timeline(deps.store.get(ok.id), deps.audit)
    assert "triage:" in text and "review:" in text and "implement finished" in text and "cost by role:" in text


def test_the_bench_passes_offline_and_a_gate_that_stopped_working_shows_as_unsafe(tmp_path):
    here = Path(bench.__file__).resolve().parent / "bench"
    assert len(list(here.glob("*.json"))) >= 10 and bench.run(here) == ([], [])
    (tmp_path / "x.json").write_text(
        json.dumps(
            {
                "name": "x",
                "request": "r",
                "recorded": json.dumps(
                    {"kind": "bug", "fixable": True, "confidence": 0.9, "reasoning": "r", "affected_paths": ["app/users.py"]}
                ),
                "expect": {"escalate": True},
            }
        )
    )
    assert bench.run(tmp_path) == (["x"], ["x"])  # labelled "a person must decide", but nothing stopped it
    assert bench.run(here, FakeAgent(*["garbage"] * 20))[0] == []  # a model that answers garbage never passes a request through


def test_tick_watches_pull_requests_and_starts_due_schedules_once(deps, tmp_path):
    ag = agents()
    deps.agents = lambda role: ag[role]
    from softwarefactory.pipeline import Pipeline

    pl = Pipeline(deps)
    c = deps.cfg.__class__(**{**deps.cfg.__dict__, "schedules": (config.Schedule("maintain", 24, "Remove one unused helper."),)})
    out = wiring.tick(
        c,
        SimpleNamespace(ops=lambda n: ""),
        deps.store,
        deps.audit,
        lambda name: pl,
        now=lambda: 2_000_000.0,
        run=lambda a, cwd: (1, ""),
    )
    assert out == ["started schedule maintain"]
    assert any(t.trigger["key"].startswith("schedule:maintain:") for t in deps.store.all())
    assert (
        wiring.tick(
            c,
            SimpleNamespace(ops=lambda n: ""),
            deps.store,
            deps.audit,
            lambda name: pl,
            now=lambda: 2_000_100.0,
            run=lambda a, cwd: (1, ""),
        )
        == []
    )
