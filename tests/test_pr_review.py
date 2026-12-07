"""Review on the PR (PLAN_TWIN.md phase 3): a review that asks for changes opens the draft PR, each round is a review comment by the bot
marked as the reviewer's, the fixes are commits, a clean review only marks the PR ready, and a person's "changes requested" feeds rework."""

import json

from test_github import gh, pl
from test_pipeline import APPROVE, FIXED, IMPL, agents, changes, run

from softwarefactory import github
from softwarefactory.agents import FakeAgent
from softwarefactory.pipeline import Pipeline
from softwarefactory.review import Review, ReviewFinding
from softwarefactory.tasks import State, Task


def test_a_clean_first_review_opens_the_draft_and_never_marks_it_ready_alone(deps):
    t = run(deps, agents())
    assert (
        deps.publisher.events == ["open"] and t.pr_url
    )  # no rounds to show; ready is for a PR that went through review on GitHub


def test_review_rounds_happen_on_the_pr_and_a_clean_round_marks_it_ready(deps):
    a = agents(review=FakeAgent(changes("major"), APPROVE), rework=FakeAgent(lambda cwd: (IMPL(2)(cwd), FIXED)[1]))
    t = run(deps, a)
    assert deps.publisher.events == ["open", "review 1: changes", "push", "push", "review 2: approve", "ready"]
    assert t.state is State.IN_REVIEW and t.rework_rounds == 1
    posts = deps.notify.posts
    assert any(p.startswith("Draft PR opened") for p in posts) and any(p.startswith("Review round 1: 1 blocking") for p in posts)
    assert any(e["event"] == "pr.ready" for e in deps.audit.read())


def test_a_persons_changes_requested_feeds_one_more_rework_round(deps):
    t = run(deps, agents())
    deps.publisher.asks = ["ana on app/users.py: please return 404, not None"]
    rework = FakeAgent(lambda cwd: (IMPL(5)(cwd), "{}")[1])
    deps.agents = lambda role: {**agents(), "rework": rework}[role]
    reviews = [{"state": "CHANGES_REQUESTED", "author": {"login": "ana"}, "submittedAt": "2026-12-07T10:00:00Z"}]
    assert github.watch_once(deps.store, pl(deps), gh(reviews=reviews)) == [f"{t.id}: changes requested"]
    assert "please return 404" in rework.calls[0]["prompt"] and deps.store.get(t.id).rework_rounds == 1
    assert deps.publisher.events[-1] == "ready"
    assert github.watch_once(deps.store, pl(deps), gh(reviews=reviews)) != [f"{t.id}: changes requested"]  # the same ask, once


def test_a_bots_changes_requested_is_not_a_persons():
    bot = [{"state": "CHANGES_REQUESTED", "author": {"login": "factory-app[bot]"}, "submittedAt": "2026-12-07T10:00:00Z"}]
    assert github.changes_requested_at(bot) == ""


def test_changes_requested_after_the_cap_goes_to_a_person(deps):
    t = run(deps, agents())
    t.rework_rounds = deps.cfg.max_rework_rounds
    deps.store.save(t)
    out = Pipeline(deps).on_changes_requested(t.id)
    assert out.state is State.ESCALATED and "after the rework cap" in out.escalation[0]


def test_the_review_comment_says_whose_review_it_is():
    rev = Review("changes", (ReviewFinding("F1", "major", "app/x.py", "None for a missing user"),))
    body = github.review_body(rev, 2)
    assert body.startswith("**Codex review**, round 2: changes") and "`F1` **major** `app/x.py`" in body


def test_the_github_publisher_pushes_reviews_reads_asks_and_marks_ready():
    calls = []
    graph = {"data": {"repository": {"pullRequest": {
        "reviewThreads": {"nodes": [
            {"isResolved": False, "comments": {"nodes": [{"author": {"login": "ana"}, "path": "app/x.py", "body": "rename this"}]}},
            {"isResolved": True, "comments": {"nodes": [{"author": {"login": "ana"}, "path": "a", "body": "done"}]}}]},
        "reviews": {"nodes": [{"author": {"login": "ben"}, "body": "needs a test"}, {"author": {"login": "x[bot]"}, "body": "bot"}]}}}}}  # fmt: skip

    def fake(argv, cwd):
        calls.append(argv)
        if argv[:3] == ["git", "diff", "--cached"]:
            return 1, ""
        if argv[:3] == ["gh", "api", "graphql"]:
            return 0, json.dumps(graph)
        return 0, "h9\n" if argv[1] == "rev-parse" else ""

    p = github.GhPublisher(fake, "main")
    t = Task("t1", {}, "t", branch="factory/t1", worktree="/wt", pr_url="https://github.com/o/r/pull/7")
    p.push(t, "Rework round 1")
    assert t.head == "h9" and any(c[:2] == ["git", "commit"] or "commit" in c for c in calls)
    p.post_review(t, Review("approve", ()), 2)
    assert ["gh", "pr", "review", t.pr_url, "--comment"] == calls[-1][:5]
    assert p.unresolved(t) == ["ana on app/x.py: rename this", "ben requested changes: needs a test"]
    assert "number=7" in calls[-1]
    p.mark_ready(t)
    assert calls[-1] == ["gh", "pr", "ready", t.pr_url] and not any("merge" in c for c in calls)


def test_a_merge_is_told_in_the_thread(deps):
    from softwarefactory.actors import human

    t = run(deps, agents())
    Pipeline(deps).on_ci(t.id, True)
    Pipeline(deps).record_merge(t.id, human("ruchir"))
    assert deps.notify.posts[-1].startswith("Merged by ruchir")
