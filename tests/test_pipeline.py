"""The whole loop on a real temporary git repo with scripted agents: triage, gate, plan, claim, worktree, implement, checks, blind
review, rework, draft PR, human merge. No model, no network."""

import json

import pytest
from conftest import chat_trigger, git

from softwarefactory.actors import FACTORY, HumanOnly, from_login, human
from softwarefactory.agents import FakeAgent
from softwarefactory.pipeline import Pipeline
from softwarefactory.tasks import State

TRIAGE_OK = json.dumps(
    {"kind": "bug", "fixable": True, "confidence": 0.9, "reasoning": "missing 404", "affected_paths": ["app/users.py"]}
)
APPROVE = json.dumps({"verdict": "approve", "findings": []})


def changes(*sev):
    return json.dumps(
        {
            "verdict": "changes",
            "findings": [{"id": f"F{i}", "severity": s, "file": "app/users.py", "summary": "x"} for i, s in enumerate(sev, 1)],
        }
    )


def writes(**files):
    def do(cwd):
        from pathlib import Path

        for name, text in files.items():
            p = Path(cwd) / name.replace("__", "/")
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(text)
        return "done"

    return do


def IMPL(n=1):
    return writes(
        **{
            "app__users.py": "def get(i):\n    return {'id': i} if i else None\n",
            f"tests__test_users_{n}.py": "def test_new():\n    assert True\n",
        }
    )


FIXED = json.dumps(
    {"answers": [{"finding": "F1", "action": "fixed", "failing_test": "tests/test_users_2.py::test_new", "fix": "handled"}]}
)


def run(deps, agents, trigger=None):
    deps.agents = lambda role: agents[role]
    return Pipeline(deps).start(trigger or chat_trigger())


def agents(**kw):
    base = {
        "triage": FakeAgent(TRIAGE_OK),
        "plan": FakeAgent("1. fix get\n2. add test"),
        "implement": FakeAgent(IMPL()),
        "review": FakeAgent(APPROVE),
        "rework": FakeAgent(),
    }
    return {**base, **kw}


def test_a_task_goes_from_chat_to_a_draft_pr_and_only_a_human_merges_it(deps):
    t = run(deps, agents())
    assert t.state is State.IN_REVIEW and t.pr_url and t.rework_rounds == 0
    assert deps.publisher.opened and "Only a person can merge" in deps.notify.posts[-1]
    assert "factory/" + t.id in git(deps.cfg.repo, "branch")
    assert (deps.worktrees.path(t.id) / "tests" / "test_users_1.py").exists()
    assert git(deps.cfg.repo, "status", "--porcelain") == ""  # the main checkout was never touched
    Pipeline(deps).on_ci(t.id, True)
    assert deps.store.get(t.id).state is State.READY and "Ready for a person to merge" in deps.notify.posts[-1]
    assert deps.publisher.events[-1] == "ready"  # out of draft: GitHub will not merge a draft
    pipe = Pipeline(deps)
    for bad in (FACTORY, from_login("github-actions[bot]")):
        with pytest.raises(HumanOnly):
            pipe.record_merge(t.id, bad)
    assert pipe.record_merge(t.id, human("ruchir")).state is State.MERGED
    assert deps.claims.held() == {} and not deps.worktrees.path(t.id).exists()
    assert deps.audit.verify()[0]


def test_every_agent_call_is_a_fresh_audited_session(deps):
    run(deps, agents())
    starts = [r for r in deps.audit.read() if r["event"] == "agent.start"]
    assert [r["data"]["role"] for r in starts] == ["triage", "plan", "implement", "review"]
    assert len({r["data"]["session"] for r in starts}) == len(starts)  # never the same session twice
    assert all(r["actor"]["id"] == "factory" for r in starts)


def test_someone_not_allowed_to_trigger_starts_nothing(deps):
    assert run(deps, agents(), chat_trigger(who="stranger")) is None
    assert deps.store.all() == [] and any(r["event"] == "trigger.refused" for r in deps.audit.read())


def test_the_same_request_twice_is_one_task(deps):
    a = run(deps, agents())
    b = Pipeline(deps).start(chat_trigger())
    assert a.id == b.id and "Already on it" in deps.notify.posts[-1]


@pytest.mark.parametrize(
    "verdict",
    [
        {"kind": "bug", "fixable": True, "confidence": 0.9, "reasoning": "r", "injection_suspected": True},
        {"kind": "bug", "fixable": True, "confidence": 0.9, "reasoning": "r", "out_of_scope": True},
        {"kind": "bug", "fixable": False, "confidence": 0.9, "reasoning": "r"},
        {"kind": "bug", "fixable": True, "confidence": 0.2, "reasoning": "r"},
        {"kind": "infra", "fixable": True, "confidence": 0.99, "reasoning": "r"},
        {"kind": "bug", "fixable": True, "confidence": 0.99, "reasoning": "r", "affected_paths": ["app/payments/charge.py"]},
    ],
)
def test_triage_and_the_gate_send_the_task_to_a_person_before_anything_is_built(deps, verdict):
    t = run(deps, agents(triage=FakeAgent(json.dumps({"affected_paths": [], **verdict}))))
    assert t.state is State.ESCALATED and t.escalation and not deps.worktrees.path(t.id).exists()
    assert "Needs a person" in deps.notify.posts[-1]


def test_a_verdict_that_cannot_be_read_fails_closed(deps):
    for bad in ("not json", "{}", json.dumps({"kind": "bug"}), RuntimeError("model down")):
        deps.store.root.joinpath("x").mkdir(exist_ok=True)
        t = run(deps, agents(triage=FakeAgent(bad)), chat_trigger(key=f"k{bad!s}"[:20]))
        assert t.state is State.ESCALATED and "triage failed" in t.escalation[0]


def test_the_real_diff_is_gated_again_whatever_triage_said(deps):
    pay = writes(**{"app__payments__charge.py": "x = 1\n", "tests__test_c.py": "def test_c():\n    assert 1\n"})
    t = run(deps, agents(implement=FakeAgent(pay)))
    assert t.state is State.ESCALATED and any(r.startswith("payment") for r in t.escalation) and not deps.publisher.opened


def test_failed_checks_loop_back_to_the_same_worktree_then_pass(deps):
    calls = iter([(1, "pre-commit failed"), (0, "")])
    object.__setattr__(deps.cfg, "external_checks", (("pre-commit",),))
    deps.run = lambda argv, cwd: next(calls)
    a = agents(rework=FakeAgent(IMPL(2)))
    t = run(deps, a)
    assert t.state is State.IN_REVIEW and t.rework_rounds == 1 and t.worktree == str(deps.worktrees.path(t.id))
    assert any(
        "pre-commit" in r["data"].get("problems", [""])[0]
        for r in deps.audit.read()
        if r["event"] == "task.state" and r["data"].get("to") == "claimed"
    )


def test_blocking_findings_go_back_and_every_one_must_be_answered(deps):
    a = agents(
        review=FakeAgent(changes("major"), APPROVE),
        rework=FakeAgent(lambda cwd: (IMPL(2)(cwd), FIXED)[1]),
    )
    t = run(deps, a)
    assert t.state is State.IN_REVIEW and t.rework_rounds == 1
    assert "F1 [major]" in a["rework"].calls[0]["prompt"] and "untrusted" in a["rework"].calls[0]["prompt"]


def test_an_unanswered_finding_is_another_round_not_a_pass(deps):
    a = agents(
        review=FakeAgent(changes("blocker"), APPROVE, APPROVE),
        rework=FakeAgent(lambda cwd: (IMPL(2)(cwd), "{}")[1], lambda cwd: (IMPL(3)(cwd), FIXED)[1]),
    )
    t = run(deps, a)
    assert t.rework_rounds == 2 and t.state is State.IN_REVIEW


def test_the_rework_cap_hands_the_task_to_a_person(deps):
    a = agents(
        review=FakeAgent(*[changes("blocker")] * 4),
        rework=FakeAgent(*[lambda cwd, n=n: (IMPL(n)(cwd), FIXED)[1] for n in (2, 3, 4)]),
    )
    t = run(deps, a)
    assert t.state is State.ESCALATED and "rework cap (2) reached" in t.escalation[0]
    assert (
        deps.publisher.events[0] == "open" and "ready" not in deps.publisher.events
    )  # the rounds are on a draft that stays a draft
    assert deps.claims.held() == {}


def test_disputing_every_finding_goes_to_a_person_not_around_the_loop(deps):
    dispute = json.dumps({"answers": [{"finding": "F1", "action": "disputed", "reason": "the docstring says None is right"}]})
    t = run(deps, agents(review=FakeAgent(changes("major")), rework=FakeAgent(dispute)))
    assert t.state is State.ESCALATED and "disputes every blocking finding" in t.escalation[0]


def test_the_reviewer_is_blind_to_the_implementer(deps):
    a = agents()
    run(deps, a)
    prompt = a["review"].calls[0]["prompt"]
    assert "def get" in prompt and "fix get" not in prompt  # sees the diff, never the plan
    assert a["review"].calls[0]["tools"] == ("Read", "Grep", "Glob")  # read-only


def test_a_second_task_cannot_take_files_another_task_holds(deps):
    deps.claims.claim("other-task", ["app/users.py"])
    t = run(deps, agents())
    assert t.state is State.PLANNED and "Waiting" in deps.notify.posts[-1] and not deps.worktrees.path(t.id).exists()
    pl = Pipeline(deps)
    n = len(deps.notify.posts)
    assert pl.resume_parked(t).state is State.PLANNED and len(deps.notify.posts) == n  # still held: no new chat post
    deps.claims.release("other-task")
    t = pl.resume_parked(deps.store.get(t.id))
    assert t.state is not State.PLANNED and not t.parked and deps.worktrees.path(t.id).exists()  # built from the saved plan


def test_red_to_green_is_enforced_for_bug_fixes_when_a_test_command_is_set(deps):
    object.__setattr__(deps.cfg, "test_command", ("pytest",))
    deps.run = lambda argv, cwd: (0, "")  # the new test passes on the base too: it tests nothing
    t = run(
        deps, agents(review=FakeAgent(APPROVE), rework=FakeAgent(*[lambda cwd, n=n: (IMPL(n)(cwd), FIXED)[1] for n in (2, 3)]))
    )
    assert t.state is State.ESCALATED and any("red-to-green" in r for r in t.escalation)


def test_bytecode_from_running_tests_never_enters_the_change(deps):
    """Live run: pytest in the worktree wrote tests/__pycache__/*.pyc, which red-to-green took for a new test and git would have added."""
    from softwarefactory import checks
    from softwarefactory.sandbox.runner import NO_CACHE_ENV, sandbox_env

    assert NO_CACHE_ENV.items() <= sandbox_env("http://p:1").items()
    assert checks.NOT_SOURCE.search("tests/__pycache__/test_users.cpython-311.pyc") and not checks.NOT_SOURCE.search(
        "tests/test_users.py"
    )
    wt, _ = deps.worktrees.create("t9", "main")
    (wt / "tests" / "__pycache__").mkdir()
    (wt / "tests" / "__pycache__" / "x.pyc").write_bytes(b"\0")
    (wt / "tests" / "test_new.py").write_text("def test_x():\n    pass\n")
    assert deps.worktrees.files("t9", "main") == ["tests/test_new.py"]


def test_a_test_added_to_an_existing_test_file_counts_for_red_to_green(deps):
    """Live run: the plan added the failing test to tests/test_users.py, and red-to-green said "the change adds no new test"."""
    object.__setattr__(deps.cfg, "test_command", ("pytest",))
    old = (deps.cfg.repo / "tests" / "test_users.py").read_text()
    impl2 = writes(**{"app__users.py": "def get(i):\n    return {'id': i} if i else None\n",
                      "tests__test_users.py": old + "\n\ndef test_missing():\n    assert get(0) is None\n"})  # fmt: skip
    seen = []
    deps.run = lambda argv, cwd: (seen.append(cwd) or (1 if "-base" in cwd else 0), "")  # red on base, green with the fix
    t = run(deps, agents(implement=FakeAgent(impl2)))
    assert t.state is State.IN_REVIEW and t.pr_url and any("-base" in c for c in seen)


def test_a_review_that_fails_or_cannot_be_read_goes_to_a_person_never_through(deps):
    t = run(deps, agents(review=FakeAgent("I looked and it seems fine")))
    assert t.state is State.ESCALATED and "blind review failed" in " ".join(t.escalation) and not t.pr_url
