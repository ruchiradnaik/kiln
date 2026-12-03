"""The safety rules in SAFETY.md, one test each: the rules that must never bend."""

import pytest

from softwarefactory import config
from softwarefactory.actors import FACTORY, Actor, HumanOnly, from_login, human, require_human
from softwarefactory.agents import AgentError, assert_no_secrets
from softwarefactory.audit import AuditLog
from softwarefactory.config import ConfigError
from softwarefactory.tasks import State, TransitionError
from softwarefactory.triggers import Trigger, may_trigger, parse_chat_trigger
from softwarefactory.twins import TwinForbidden, TwinProfile


def test_rule1_auto_merge_cannot_be_configured(tmp_path):
    (tmp_path / "factory.toml").write_text('repo = "."\nauto_merge = true\n')
    with pytest.raises(ConfigError, match="human merges"):
        config.load(tmp_path / "factory.toml")


def test_rule1_only_a_human_can_be_recorded_as_the_merger(deps):
    t, _ = deps.store.create(Trigger("issue", "o/r#1", "x", human("a")), "x")
    for s in (State.PLANNED, State.CLAIMED, State.IN_REVIEW, State.READY):
        deps.store.transition(t, s, FACTORY)
    for who in (FACTORY, from_login("dependabot[bot]"), Actor("twin", "ruchir")):
        with pytest.raises(HumanOnly):
            deps.store.transition(t, State.MERGED, who)
    deps.store.transition(t, State.MERGED, human("ruchir"))
    assert t.state is State.MERGED


def test_a_bot_login_is_never_a_human():
    assert from_login("selfheal[bot]").kind == "bot" and from_login("ruchir").kind == "human"
    with pytest.raises(HumanOnly):
        require_human(from_login("x[bot]"), "approving")


def test_states_cannot_be_skipped_and_final_states_are_final(deps):
    t, _ = deps.store.create(Trigger("issue", "o/r#2", "x", human("a")), "x")
    with pytest.raises(TransitionError):
        deps.store.transition(t, State.READY, FACTORY)  # decided -> ready: no
    deps.store.escalate(t, ["why"], FACTORY)
    with pytest.raises(TransitionError):
        deps.store.transition(t, State.PLANNED, FACTORY)


def test_rule7_the_rework_cap_has_a_hard_maximum(tmp_path):
    (tmp_path / "factory.toml").write_text('repo = "."\nmax_rework_rounds = 99\n')
    with pytest.raises(ConfigError):
        config.load(tmp_path / "factory.toml")


def test_rule5_credential_looking_variables_never_reach_the_sandbox():
    assert assert_no_secrets({"PATH": "/bin", "LANG": "C"})
    for name in ("GITHUB_TOKEN", "CLAUDE_CODE_OAUTH_TOKEN", "AWS_SECRET_ACCESS_KEY", "DB_PASSWORD"):
        with pytest.raises(AgentError):
            assert_no_secrets({name: "x"})


def test_rule9_a_twin_advises_and_nothing_else():
    t = TwinProfile("ruchir", consent=True)
    t.perform("discuss")
    t.perform("propose")
    for act in ("approve", "merge", "commit", "push"):
        with pytest.raises(TwinForbidden):
            t.perform(act)
    assert t.actor.label == "twin of ruchir"  # every twin message is labelled as the twin


def test_only_listed_humans_can_trigger_from_chat(cfg):
    ok = Trigger("chat", "k", "x", human("ruchir"))
    assert may_trigger(ok.actor, cfg)
    assert not may_trigger(human("stranger"), cfg)
    assert not may_trigger(from_login("ruchir[bot]"), cfg)
    assert not may_trigger(Actor("twin", "ruchir"), cfg)


def test_the_trigger_is_explicit():
    assert parse_chat_trigger("@factory build a retry on the users endpoint") == "a retry on the users endpoint"
    assert parse_chat_trigger("<@factory> build x") == "x"
    for text in ("we should build x", "@factory what do you think?", "@factory build", "hey @factory build x"):
        assert parse_chat_trigger(text) is None


def test_the_audit_log_is_tamper_evident_and_redacts_tokens(tmp_path):
    log = AuditLog(tmp_path / "a.jsonl")
    log.append("x", "t1", FACTORY, note="token ghp_abcdefghijklmnopqrstuvwxyz0123456789 leaked", cost_usd=0.12)
    log.append("y", "t1", human("r"))
    assert log.verify() == (True, "ok")
    assert "ghp_" not in (tmp_path / "a.jsonl").read_text()
    rows = (tmp_path / "a.jsonl").read_text().splitlines()
    (tmp_path / "a.jsonl").write_text(rows[1] + "\n" + rows[0] + "\n")  # reordered
    assert not log.verify()[0]
    assert not AuditLog(tmp_path / "missing.jsonl").read()


def test_the_same_trigger_never_starts_two_tasks(deps):
    trig = Trigger("incident", "orders:/users:500", "x", FACTORY)
    a, created = deps.store.create(trig, "x")
    b, created2 = deps.store.create(trig, "x")
    assert created and not created2 and a.id == b.id
    deps.store.escalate(a, ["done"], FACTORY)
    _, created3 = deps.store.create(trig, "x")
    assert created3  # a finished task does not block a new one
