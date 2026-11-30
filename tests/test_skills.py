"""The skills are instructions; these tests keep them well formed and keep the code that loads them honest."""

import json
import re
from pathlib import Path

import pytest
from test_pipeline import agents, run

from softwarefactory import pipeline
from softwarefactory.agents import FakeAgent
from softwarefactory.sandbox.runner import ROLES
from softwarefactory.tasks import State

SKILLS = Path(pipeline.SKILLS)
NAMES = sorted(p.parent.name for p in SKILLS.glob("*/SKILL.md"))


@pytest.mark.parametrize("name", NAMES)
def test_every_skill_has_frontmatter_that_matches_its_folder_and_says_when_to_use_it(name):
    text = (SKILLS / name / "SKILL.md").read_text()
    m = re.match(r"---\nname: ([\w-]+)\ndescription: (.+)\n---\n", text)
    assert m and m.group(1) == name and m.group(2).startswith("Use ")


def test_the_index_lists_every_skill_and_only_real_ones():
    index = (SKILLS / "using-factory" / "SKILL.md").read_text()
    listed = set(re.findall(r"`([a-z-]+)`", index)) & set(NAMES)
    assert set(NAMES) - {"using-factory"} <= listed
    for name in re.findall(r"\| `([a-z-]+)` \|", index):
        assert name in NAMES


def test_every_role_a_stage_runs_under_has_a_skill_and_a_sandbox_role():
    for role in ("triage", "clarify", "plan", "implement", "review", "rework"):
        assert role in NAMES and role in ROLES


def test_build_sessions_get_verify_and_bugs_also_get_debug():
    assert "Evidence before claims" in pipeline.stage_skills("implement", "feature")
    assert "root cause" in pipeline.stage_skills("implement", "bug") and "root cause" not in pipeline.stage_skills(
        "implement", "feature"
    )
    assert "root cause" in pipeline.stage_skills("rework", "bug") and "root cause" not in pipeline.stage_skills("review", "bug")


def test_an_implementer_that_stops_hands_the_question_to_a_person(deps):
    out = "STATUS: NEEDS_CONTEXT\nCHANGED: nothing\nCONCERNS: should a missing user be 404 or an empty object?"
    t = run(deps, agents(implement=FakeAgent(out)))
    assert t.state is State.ESCALATED and "NEEDS_CONTEXT" in t.escalation[0] and "404 or an empty object" in t.escalation[1]
    assert not deps.notify.posts[-1].startswith("Ready")


FEATURE = json.dumps(
    {"kind": "feature", "fixable": True, "confidence": 0.9, "reasoning": "r", "affected_paths": ["app/users.py"]}
)


def test_a_feature_request_gets_questions_before_any_plan(deps):
    ask, plan = FakeAgent("1. Should a deleted user return 404 (A, recommended) or 410 (B)?"), FakeAgent("plan")
    t = run(deps, agents(triage=FakeAgent(FEATURE), clarify=ask, plan=plan))
    assert t.state is State.ESCALATED and "404 (A" in t.escalation[1] and plan.calls == []


def test_no_open_questions_means_the_feature_goes_straight_to_a_draft_pr(deps):
    t = run(deps, agents(triage=FakeAgent(FEATURE), clarify=FakeAgent("none")))
    assert t.pr_url and t.state is not State.ESCALATED
