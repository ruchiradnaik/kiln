"""The always-on twin (PLAN_TWIN.md phase 2): consent at setup, pause and resume, a handoff that takes a thread over, and a twin that picks
up features and bug fixes by itself, labelled, in its own name, and never for a person who may not start work."""

import json
from dataclasses import replace

import pytest
from test_service import Rig, msg, pipe

from softwarefactory import intake, slack, wizard
from softwarefactory.agents import FakeAgent
from softwarefactory.chat import Message
from softwarefactory.pipeline import Pipeline
from softwarefactory.tasks import State
from softwarefactory.triggers import Trigger


@pytest.fixture
def on(deps, tmp_path):
    """A rig where ruchir consented at setup; `kinds` are the intake classifier's answers."""

    def make(*kinds, twins=("ruchir",)):
        deps.cfg = replace(deps.cfg, twins=tuple(twins))
        r = Rig(deps, tmp_path)
        r.intake = FakeAgent(*[json.dumps({"kind": k}) for k in kinds])
        r.service.intake_agent = lambda: r.intake
        return r

    return make


def hear(r, text, user="sam", thread="t1"):
    m = msg(text, user=user, thread=thread)
    r.adapter.log.append(m)
    r.service.handle(m)


def test_handoff_phrases_are_found_by_code():
    for t in ("can you hand this to my twin?", "@twin take it from here", "twin, take over", "my twin will take this"):
        assert intake.is_handoff(t), t
    for t in ("my twin is great", "take it from here, Sam", "hand this to Sam"):
        assert not intake.is_handoff(t), t


def test_the_classifier_acts_only_on_a_clear_feature_or_bug():
    assert intake.classify(FakeAgent('{"kind": "bug"}'), "GET /users/7 returns a 500 since this morning", ".") == "bug"
    assert intake.classify(FakeAgent('{"kind": "ship it"}'), "please do whatever you think is right", ".") == "other"
    assert intake.classify(FakeAgent(RuntimeError("down")), "the export button does nothing at all", ".") == "other"
    assert intake.classify(FakeAgent(), "lgtm thanks", ".") == "other"  # too short: no model call at all


def test_a_twin_picks_up_a_bug_fix_announces_it_and_builds_in_its_own_name(on, deps):
    r = on("bug")
    pipe(deps)
    hear(r, "GET /users/7 returns a 500 since this morning, can someone look")
    assert r.adapter.posts[0].startswith("[twin of ruchir] I see a bug fix here")
    (t,) = r.tasks()
    assert t.trigger["source"] == "twin" and t.trigger["actor"] == "ruchir" and t.pr_url
    created = next(e for e in deps.audit.read() if e["event"] == "task.created")
    assert created["actor"] == {"kind": "twin", "id": "ruchir"}  # the twin, never the person
    hear(r, "also the 404 page is broken on mobile safari for everyone")  # same thread: one pickup per thread
    assert len(r.tasks()) == 1 and r.intake.calls.__len__() == 1


def test_chatter_and_paused_twins_start_nothing(on, deps):
    r = on("other", "feature")
    hear(r, "what time is the retro on friday, does anyone know", thread="a")
    assert r.tasks() == [] and r.adapter.posts == []
    r.say("@factory twin pause")
    assert "Paused" in r.adapter.posts[-1] and r.twins.get("ruchir").paused
    hear(r, "add a CSV export to the users page please", thread="b")
    assert r.tasks() == [] and len(r.intake.calls) == 1  # paused: not even classified
    r.say("@factory twin resume")
    assert not r.twins.get("ruchir").paused


def test_without_consent_there_is_no_always_on_twin(on, deps):
    r = on("feature", twins=())
    hear(r, "add a CSV export to the users page please")
    assert r.tasks() == [] and r.intake.calls == []


def test_a_twin_whose_person_may_not_start_work_does_nothing(on, deps):
    r = on("feature", twins=("sam",))
    hear(r, "add a CSV export to the users page please", user="sam")
    assert r.tasks() == [] and deps.audit.read()[-1]["event"] == "trigger.refused"
    assert not Pipeline(deps).start(Trigger("twin", "k", "x", r.twins.get("sam").actor))  # code refuses it too


def test_a_handoff_takes_the_whole_thread_over(on, deps):
    r = on("other", "other")
    pipe(deps)
    hear(r, "the users endpoint should return 404 for a missing user", user="ruchir")
    hear(r, "agreed, with an error body", user="sam")
    hear(r, "ok hand this to my twin", user="ruchir")
    assert "[twin of ruchir] ruchir handed this thread to me" in r.adapter.posts[0]
    (t,) = r.tasks()
    assert "404 for a missing user" in t.request and "error body" in t.request and "hand this" not in t.request
    assert len(r.intake.calls) == 2  # the two plain messages were classed; the handoff costs no model call


def test_only_the_writers_own_twin_takes_a_handoff(on, deps):
    r = on(twins=("ruchir",))
    hear(r, "hand this to my twin", user="sam")
    assert r.tasks() == [] and r.adapter.posts == []


def test_a_twins_gate_stop_names_its_person(on, deps):
    r = on("feature")
    infra = json.dumps(
        {"kind": "feature", "fixable": True, "confidence": 0.9, "reasoning": "r", "affected_paths": ["terraform/main.tf"]}
    )
    pipe(deps, triage=FakeAgent(infra))
    hear(r, "add a second region to the terraform for the api please")
    (t,) = r.tasks()
    assert t.state is State.ESCALATED and r.adapter.posts[-1].startswith("Needs ruchir (this twin's person): infra")


def test_consent_is_given_at_setup_and_written_to_the_config():
    a = {
        "triggerers": ["a@x.io"],
        "reviewer": "claude",
        "repos": [{"name": "api", "path": "/r", "description": "d"}],
        "twins": ["a@x.io"],
    }
    assert 'twins = ["a@x.io"]' in wizard.render(a)
    assert "twins =" not in wizard.render({**a, "twins": []})


def _slack_http(api):
    ad = slack.SlackAdapter("t", "/tmp/none", api=api)
    return ad, slack.make_http("s", ad, now=lambda: 100)


def _signed(body: bytes):
    import hashlib
    import hmac

    return {
        "x-slack-request-timestamp": "100",
        "x-slack-signature": "v0=" + hmac.new(b"s", b"v0:100:" + body, hashlib.sha256).hexdigest(),
    }


def test_slack_passes_plain_channel_messages_once_and_reads_whole_threads():
    def api(m, tok, f):
        if m == "users.info":
            return {"user": {"profile": {"email": "sam@x.io"}}}
        return {"messages": [{"user": "U1", "text": "hi"}, {"bot_id": "B", "text": "yo"}]}

    ad, http = _slack_http(api)
    body = json.dumps(
        {
            "event": {
                "type": "message",
                "channel_type": "channel",
                "channel": "C",
                "ts": "1.2",
                "user": "U1",
                "text": "the export is broken",
            }
        }
    ).encode()
    assert http(_signed(body), body)[2] == Message("slack", "C", "1.2", "sam@x.io", "the export is broken")
    dup = json.dumps(
        {
            "event": {
                "type": "message",
                "channel_type": "channel",
                "channel": "C",
                "ts": "1.3",
                "user": "U1",
                "text": "<@UBOT> build x",
            }
        }
    ).encode()
    assert http(_signed(dup), dup)[2] is None  # arrives again as app_mention
    assert [(m.user, m.text, m.user_is_bot) for m in ad.history("C", "1.2")] == [
        ("sam@x.io", "hi", False),
        ("factory", "yo", True),
    ]


def test_consent_at_setup_also_makes_the_twin_discuss_a_build_request(on, deps):
    """Live run: with `twins = [...]` and no `twin on`, `@factory build` skipped the twin and went straight to the pipeline."""
    r = on()
    r.twin.answers.append("Should a cart with no shipping add 0, or be refused?")
    out = r.say("@factory build fix the 500 on GET /carts/{id}/total")
    assert out.startswith("[twin of ruchir]") and r.tasks() == []
