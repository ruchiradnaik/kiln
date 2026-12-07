"""The Vcs seam (PLAN_TWIN.md phase 5): chosen by config, and the watcher works through any adapter's `view`, not through `gh` directly."""

from dataclasses import replace

import pytest
from test_github import open_pr, pl  # noqa: F401 - the fixture

from softwarefactory import config, github, vcs
from softwarefactory.tasks import State


def test_github_is_the_default_and_planned_adapters_fail_at_start(deps):
    assert isinstance(vcs.build(deps.cfg, lambda a, c: (0, "")), github.GhPublisher)
    with pytest.raises(config.ConfigError, match="after GitHub has run live"):
        vcs.build(replace(deps.cfg, vcs="bitbucket"), lambda a, c: (0, ""))
    (deps.cfg.repo.parent / "v.toml").write_text('repo = "repo"\nvcs = "gitea"\n')
    with pytest.raises(config.ConfigError, match="vcs must be"):
        config.load(deps.cfg.repo.parent / "v.toml")


def test_the_watcher_reads_any_vcs_through_view(deps, open_pr):  # noqa: F811
    class Other:
        def view(self, url, cwd):
            return {"state": "MERGED", "merged_by": "ana", "ci": "passed", "head": "h1", "changes_at": ""}

    assert github.watch_once(deps.store, pl(deps), vcs_for=lambda repo: Other()) == [f"{open_pr.id}: merged by ana"]
    assert deps.store.get(open_pr.id).state is State.MERGED
