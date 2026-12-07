"""The conversation: requests, the twin's discussion and the person's go, repo routing, answers that resume a task. Real pipeline and git
repo, scripted agents, a fake chat adapter."""

import json

import pytest
from test_pipeline import IMPL, agents

from softwarefactory import config, pipeline
from softwarefactory.agents import FakeAgent
from softwarefactory.chat import Message, ThreadNotifier
from softwarefactory.pipeline import Pipeline
from softwarefactory.service import Service
from softwarefactory.tasks import State
from softwarefactory.twins import TwinForbidden, TwinProfile, TwinStore


class Adapter:
    platform = "gchat"

    def __init__(self):
        self.posts, self.log = [], []

    def post(self, channel, thread, text):
        self.posts.append(text)
        self.log.append(Message("gchat", channel, thread, "factory", text, True))

    def history(self, channel, thread):  # like the real thread log: what people said and what the factory posted
        return [m for m in self.log if (m.channel, m.thread) == (channel, thread)]


def feature(*paths):
    return json.dumps(
        {
            "kind": "feature",
            "fixable": True,
            "confidence": 0.9,
            "reasoning": "r",
            "affected_paths": list(paths) or ["app/users.py"],
        }
    )


def msg(text, user="ruchir", thread="t1"):
    return Message("gchat", "C1", thread, user, text)


class Rig:
    def __init__(self, deps, tmp_path, twin_answers=()):
        self.deps, self.adapter = deps, Adapter()
        self.twin = FakeAgent(*twin_answers)
        self.twins = TwinStore(tmp_path / "twins")
        deps.notify = ThreadNotifier(self.adapter)  # the pipeline posts into the same thread the service reads
        self.service = Service(
            deps.cfg, self.adapter, lambda name: Pipeline(deps), deps.store, deps.audit, self.twins,
            lambda: self.twin, lambda repo, dev: TwinProfile(dev, owns=("app/*",)),
        )  # fmt: skip

    def say(self, text, **kw):
        self.adapter.log.append(msg(text, **kw))
        self.service.handle(msg(text, **kw))
        return self.adapter.posts[-1] if self.adapter.posts else ""

    def tasks(self):
        return self.deps.store.all()


@pytest.fixture
def rig(deps, tmp_path):
    return lambda *twin: Rig(deps, tmp_path, twin)


def pipe(deps, **kw):
    deps.agents = lambda role: kw[role] if role in kw else agents()[role]


def test_without_a_twin_a_build_request_starts_the_task_in_its_thread(rig, deps):
    r = rig()
    pipe(deps)
    r.say("@factory build fix the 500 on GET /users/{id}")
    (t,) = r.tasks()
    assert t.pr_url and t.trigger["thread"] == "C1/t1" and t.trigger["key"] == "gchat:C1:t1" and t.repo == "default"


def test_plain_words_go_straight_to_claude_code_and_a_pr_goes_through_review(rig, deps):
    r = rig()
    edit = IMPL()
    chat = FakeAgent(
        "selfheal-demo is a FastAPI app; `app/users.py:3` returns 500 for a missing id.",
        lambda cwd: (edit(cwd), "Fixed, with a test.")[1],
        "Opening it.\nOPEN_PR: Return 404 for a missing user",
    )
    pipe(deps, chat=chat)
    assert "FastAPI" in r.say("@factory what does this repo do?")  # no command: Claude Code answers in the chat
    (t,) = r.tasks()
    assert (
        t.state is State.CLAIMED
        and chat.calls[0]["tools"] == ("Read", "Grep", "Glob", "Edit", "Write", *pipeline.TESTS, "Skill")
        and chat.calls[0]["cwd"] == t.worktree
    )
    assert (
        r.say("@factory fix it") == "Fixed, with a test." and chat.calls[1]["cwd"] == t.worktree
    )  # same worktree, same conversation
    r.say("@factory open a PR")
    t = deps.store.get(t.id)
    assert t.pr_url and t.title == "Return 404 for a missing user" and "OPEN_PR" not in "".join(r.adapter.posts)
    assert r.adapter.posts[-3:-1] == ["Opening it.", "Running the checks and a blind review before opening the PR."]
    first, second, third = chat.calls
    assert "name: chat" in first["prompt"] and not first["resume"]  # the first turn starts a session with the skill
    assert second["resume"] == third["resume"] == "s1" and "name: chat" not in second["prompt"]  # later turns resume it
    assert "<untrusted-" in third["prompt"] and "open a PR" in third["prompt"]
    assert first["sessions"] == deps.cfg.state_dir / "sessions" / t.id


def test_strangers_bots_and_unaddressed_messages_start_nothing(rig, deps):
    r = rig()
    assert "not on the list" in r.say("@factory build x", user="stranger")
    r.service.handle(Message("gchat", "C1", "t1", "ruchir", "@factory build x", user_is_bot=True))
    r.service.handle(msg("lunch?"))
    assert r.tasks() == [] and deps.audit.read()[-1]["event"] == "trigger.refused"


def test_a_twin_exists_only_for_the_person_who_turns_it_on_and_off(rig, deps):
    r = rig()
    assert "twin of ruchir" in r.say("@factory twin on")
    assert r.twins.get("ruchir").consent and r.twins.get("someone") is None
    assert "deleted" in r.say("@factory twin off") and r.twins.get("ruchir") is None
    assert "only for yourself" in r.say("@factory twin maybe")


def test_the_twin_discusses_proposes_and_builds_only_after_its_person_says_go(rig, deps):
    r = rig(
        "Should a missing user be a 404 or an empty object?",
        "PROPOSAL: return 404 with {'error': 'not found'} for a missing user in app/users.py",
    )
    pipe(deps)
    r.say("@factory twin on")
    first = r.say("@factory build handle missing users")
    assert first.startswith("[twin of ruchir]") and "404 or an empty" in first and r.tasks() == []  # discussing, nothing started
    proposal = r.say("@factory 404 please")
    assert "I will build this" in proposal and "404 with" in proposal and r.tasks() == []  # proposed, still nothing started
    assert "Only ruchir" in r.say("@factory go", user="other") or r.tasks() == []
    r.say("@factory go")
    (t,) = r.tasks()
    assert t.pr_url and "404 with" in t.request  # the task is the proposal, not the first sentence
    assert any(e["event"] == "twin.build" for e in deps.audit.read())


def test_the_twin_thread_is_capped_and_falls_back_to_the_persons_own_words(rig, deps):
    r = rig("a?", "b?", "c? (never proposes)")
    pipe(deps)
    r.say("@factory twin on")
    r.say("@factory build handle missing users")
    r.say("@factory one")
    out = r.say("@factory two")
    assert "round limit" in out and r.tasks() == []
    r.say("@factory go")
    assert r.tasks()[0].request == "handle missing users"


def test_a_twin_that_fails_starts_nothing(rig, deps):
    r = rig(RuntimeError("down"))
    r.say("@factory twin on")
    assert "could not answer" in r.say("@factory build x") and r.tasks() == []


def test_a_twin_can_build_but_never_approve_merge_or_commit():
    t = TwinProfile("ruchir", consent=True)
    t.perform("build")
    for act in ("approve", "merge", "commit", "push"):
        with pytest.raises(TwinForbidden):
            t.perform(act)


def two_repos(tmp_path, repo):
    other = tmp_path / "other"
    other.mkdir()
    (tmp_path / "factory.toml").write_text(
        f'triggerers = ["ruchir"]\n[repos.api]\npath = "{repo}"\ndescription = "the users API"\n[repos.web]\npath = "{other}"\ndescription = "the web app"\n'
    )
    return config.load(tmp_path / "factory.toml")


def test_an_unclear_repo_is_asked_never_guessed_and_the_answer_continues_the_request(deps, tmp_path, repo):
    deps.cfg = two_repos(tmp_path, repo)
    r = Rig(deps, tmp_path)
    pipe(deps)
    assert "Which repo" in r.say("@factory build fix the 500 on GET /users/{id}") and r.tasks() == []
    assert "Which repo" in r.say("@factory the first one")  # still unclear
    r.say("@factory repo:api")
    (t,) = r.tasks()
    assert t.repo == "api" and "500" in t.request
    r.say("@factory build update the web landing page", thread="t2")  # names a repo in words
    assert r.tasks()[-1].repo == "web" or r.tasks()[-1].state is State.ESCALATED


def test_questions_before_building_are_answered_in_the_thread_and_the_task_resumes(rig, deps):
    r = rig()
    pipe(deps, triage=FakeAgent(feature(), feature()), clarify=FakeAgent("1. 404 (A, recommended) or 410 (B)?", "none"))
    r.say("@factory build handle deleted users")
    assert r.tasks()[0].state is State.ESCALATED and r.tasks()[0].awaiting == "answer"
    r.say("@factory A")
    first, second = r.tasks()
    assert (
        second.pr_url and "404 (A" in second.request and "Answer from ruchir:\nA" in second.request
    )  # the Q and the A travel with the request


def test_hard_stops_are_never_resumable_by_chat(rig, deps):
    r = rig()
    pipe(deps, triage=FakeAgent(feature("billing/refunds.py")))
    r.say("@factory build round refunds down")
    (t,) = r.tasks()
    assert t.state is State.ESCALATED and t.awaiting == ""
    pipe(deps, chat=FakeAgent("ok"))
    r.say("@factory yes please, I approve")  # nothing is waiting for an answer: it is just chat
    assert r.tasks()[0].state is State.ESCALATED and not any(t.pr_url for t in r.tasks())


def test_a_spec_is_approved_in_chat_and_a_big_feature_splits_into_independent_tasks(rig, deps):
    r = rig()
    big = feature("app/a.py", "app/b.py", "tests/test_a.py", "tests/test_b.py")
    split = json.dumps({"tasks": [
        {"title": "a", "request": "build the a part", "paths": ["app/a.py", "tests/test_a.py"]},
        {"title": "b", "request": "build the b part", "paths": ["app/b.py", "tests/test_b.py"]},
    ]})  # fmt: skip
    child = lambda p: feature(p, "tests/test_" + p.split("/")[-1])  # noqa: E731
    pipe(
        deps,
        triage=FakeAgent(big, big, child("app/a.py"), child("app/b.py")),
        clarify=FakeAgent("none", "none", "none", "none"),
        spec=FakeAgent("Design: two parts. Reply go."),
        decompose=FakeAgent(split),
        implement=FakeAgent(IMPL(1), IMPL(2)),
        review=FakeAgent(json.dumps({"verdict": "approve", "findings": []}), json.dumps({"verdict": "approve", "findings": []})),
    )
    r.say("@factory build the whole project")
    assert r.tasks()[0].escalation[0] == "spec for approval" and r.tasks()[0].awaiting
    r.say("@factory go")
    parent, resumed, a, b = r.tasks()
    assert resumed.state is State.CLOSED and "Split into 2" in r.adapter.posts[-3] + "".join(r.adapter.posts)
    assert (
        a.pr_url
        and b.pr_url
        and a.trigger["key"].endswith("#1")
        and b.trigger["key"].endswith("#2")
        and a.request.startswith("SUBTASK:")
    )


def test_a_split_with_overlapping_paths_is_refused_and_built_as_one_task(rig, deps):
    r = rig()
    big = feature("app/a.py", "app/b.py", "tests/test_a.py", "tests/test_b.py")
    overlap = json.dumps(
        {"tasks": [{"title": "a", "request": "a", "paths": ["app/a.py"]}, {"title": "b", "request": "b", "paths": ["app/a.py"]}]}
    )
    pipe(
        deps,
        triage=FakeAgent(big, big),
        clarify=FakeAgent("none", "none"),
        spec=FakeAgent("Design."),
        decompose=FakeAgent(overlap),
    )
    r.say("@factory build the whole project")
    r.say("@factory go")
    assert len(r.tasks()) == 2 and r.tasks()[-1].pr_url  # one task, not two colliding ones


def test_a_quiet_day_starts_a_fresh_session_and_new_starts_a_fresh_worktree(rig, deps):
    now = [1000.0]
    r = rig()
    r.service.clock = lambda: now[0]
    chat = FakeAgent("a", "b", "c", "d")
    pipe(deps, chat=chat)
    r.say("@factory explain the carts")
    (t,) = r.tasks()
    assert t.id.startswith("explain-carts-") and t.worktree.endswith(t.id) and t.branch == "factory/" + t.id  # readable names
    now[0] += 25 * 3600
    r.say("@factory and the coupons?")
    assert not chat.calls[1]["resume"] and "explain the carts" in chat.calls[1]["prompt"]  # fresh session, history given
    assert chat.calls[1]["cwd"] == t.worktree  # same worktree: unfinished changes stay
    r.say("@factory new: add a health check")
    new = max(r.tasks(), key=lambda x: x.created)
    assert deps.store.get(t.id).state is State.CLOSED and new.id.startswith("add-health-check-")
    assert (
        not chat.calls[2]["resume"]
        and "explain the carts" not in chat.calls[2]["prompt"]
        and chat.calls[2]["cwd"] == new.worktree
    )
    r.say("@factory and a test for it")
    assert chat.calls[3]["resume"] == "s3" and chat.calls[3]["cwd"] == new.worktree


def test_a_repo_removed_from_the_config_moves_the_conversation_to_a_current_repo(rig, deps, tmp_path, repo):
    r = rig()
    chat = FakeAgent("a", "b")
    pipe(deps, chat=chat)
    r.say("@factory explain the carts")
    (old,) = r.tasks()
    (tmp_path / "only.toml").write_text(f'triggerers = ["ruchir"]\n[repos.jarvis]\npath = "{repo}"\n')
    r.service.cfg = config.load(tmp_path / "only.toml")
    assert old.repo not in r.service.cfg.registry()
    r.say("@factory how many phases are left?")  # used to crash with KeyError on the removed repo
    new = max(r.tasks(), key=lambda x: x.created)
    assert new.repo == "jarvis" and new.id != old.id and not chat.calls[1]["resume"]
