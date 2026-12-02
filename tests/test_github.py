"""GitHub: the draft PR is opened as the factory, and the watcher turns what happens on GitHub into task events without ever merging."""

import json

import pytest
from test_pipeline import agents, run

from softwarefactory.github import GhPublisher, ci_result, watch_once
from softwarefactory.pipeline import Pipeline
from softwarefactory.tasks import State, Task


def test_the_publisher_commits_pushes_and_opens_a_draft_only():
    calls = []

    def fake(argv, cwd):
        calls.append(argv)
        return 0, "abc123\n" if argv[1] == "rev-parse" else "https://github.com/o/r/pull/7\n" if argv[0] == "gh" else ""

    t = Task("t1", {}, "title", branch="factory/t1", worktree="/wt")
    assert GhPublisher(fake, "main").open_draft_pr(t, "title", "body") == "https://github.com/o/r/pull/7"
    assert t.head == "abc123"
    gh = next(c for c in calls if c[0] == "gh")
    assert "--draft" in gh and gh[gh.index("--base") + 1] == "main" and "merge" not in gh and "ready" not in " ".join(gh)
    assert any(c[-2:] == ["origin", "factory/t1"] for c in calls)


def test_a_failed_push_is_an_error_not_a_pr():
    with pytest.raises(RuntimeError, match="push failed"):
        GhPublisher(lambda argv, cwd: (1, "denied") if "push" in argv else (0, "x"), "main").open_draft_pr(
            Task("t", {}, "t", branch="b", worktree="/w"), "t", "b"
        )


@pytest.mark.parametrize(
    "rollup,want",
    [
        ([], "passed"),
        ([{"status": "COMPLETED", "conclusion": "SUCCESS"}, {"state": "SUCCESS"}], "passed"),
        ([{"status": "COMPLETED", "conclusion": "SUCCESS"}, {"status": "IN_PROGRESS"}], "pending"),
        ([{"status": "COMPLETED", "conclusion": "FAILURE"}, {"status": "IN_PROGRESS"}], "failed"),
        ([{"state": "PENDING"}], "pending"),
        ([{"status": "COMPLETED", "conclusion": "CANCELLED"}], "failed"),
        ([{"status": "COMPLETED", "conclusion": "SKIPPED"}], "passed"),
    ],
)
def test_ci_result(rollup, want):
    assert ci_result(rollup) == want


def gh(**info):
    return lambda argv, cwd: (0, json.dumps({"state": "OPEN", "statusCheckRollup": [], "headRefOid": "h1", **info}))


@pytest.fixture
def open_pr(deps):
    t = run(deps, agents())
    t.head = "h1"
    deps.store.save(t)
    return t


def pl(deps):
    return lambda name: Pipeline(deps)


def test_passing_ci_marks_ready_once_and_failing_ci_is_reported_once(deps, open_pr):
    fail = gh(statusCheckRollup=[{"status": "COMPLETED", "conclusion": "FAILURE"}])
    assert watch_once(deps.store, pl(deps), fail) == [f"{open_pr.id}: ci failed"]
    assert watch_once(deps.store, pl(deps), fail) == []  # the same result is not announced again
    assert deps.notify.posts[-1] == "CI failed; not ready."
    assert watch_once(deps.store, pl(deps), gh()) == [f"{open_pr.id}: ci passed"]
    assert deps.store.get(open_pr.id).state is State.READY and "Ready for a person to merge" in deps.notify.posts[-1]


def test_a_push_by_a_person_is_recorded_and_a_human_merge_is_recorded_with_the_merger(deps, open_pr):
    watch_once(deps.store, pl(deps), gh(headRefOid="h2"))
    assert deps.store.get(open_pr.id).human_edits
    out = watch_once(deps.store, pl(deps), gh(state="MERGED", mergedBy={"login": "ruchir"}, headRefOid="h2"))
    t = deps.store.get(open_pr.id)
    assert out == [f"{open_pr.id}: merged by ruchir"] and t.state is State.MERGED
    assert not deps.worktrees.path(t.id).exists()  # the worktree is dropped after the merge


def test_a_bot_cannot_be_the_merger_of_record_and_a_closed_pr_closes_the_task(deps, open_pr):
    out = watch_once(deps.store, pl(deps), gh(state="MERGED", mergedBy={"login": "dependabot[bot]"}))
    assert "HumanOnly" in out[0] and deps.store.get(open_pr.id).state is not State.MERGED
    watch_once(deps.store, pl(deps), gh(state="CLOSED"))
    assert deps.store.get(open_pr.id).state is State.CLOSED


def test_an_unreadable_answer_or_a_failing_gh_changes_nothing(deps, open_pr):
    assert watch_once(deps.store, pl(deps), lambda a, c: (1, "boom")) == []
    assert watch_once(deps.store, pl(deps), lambda a, c: (0, "not json")) == [
        f"{open_pr.id}: JSONDecodeError: Expecting value: line 1 column 1 (char 0)"
    ]
    assert deps.store.get(open_pr.id).state is State.IN_REVIEW
