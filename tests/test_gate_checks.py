import pytest

from softwarefactory import checks, merge_brief
from softwarefactory.config import Scope
from softwarefactory.gate import Decision, Gate, combine


def diff(path, added=(), removed=(), new=False, deleted=False):
    head = (
        f"diff --git a/{path} b/{path}\n"
        + ("new file mode 100644\n" if new else "")
        + ("deleted file mode 100644\n" if deleted else "")
    )
    return head + f"--- a/{path}\n+++ b/{path}\n@@\n" + "".join(f"-{r}\n" for r in removed) + "".join(f"+{a}\n" for a in added)


@pytest.mark.parametrize(
    "path,code",
    [
        ("app/payments/charge.py", "payment"),
        ("infra/main.tf", "infra"),
        ("deploy/Dockerfile", "infra"),
        (".github/workflows/ci.yml", "infra"),
        ("api/openapi.yaml", "contract"),
        ("app/auth/session.py", "high-risk"),
        (".env", "protected"),
        ("CODEOWNERS", "protected"),
    ],
)
def test_hard_escalation_rules(path, code):
    d = Gate().evaluate([path])
    assert d.escalate and any(r.startswith(code) for r in d.reasons)


def test_a_plain_fix_passes_and_the_diff_content_is_checked_too():
    assert not Gate().evaluate(["app/users.py"], diff("app/users.py", added=["return {}"])).escalate
    assert Gate().evaluate(["app/users.py"], diff("app/users.py", added=["stripe.Charge.create(x)"])).escalate


def test_triage_classes_that_a_person_decides_escalate_whatever_the_files_are():
    for kind in ("infra", "design", "contract"):
        assert Gate().evaluate(["app/users.py"], "", kind).escalate


def test_extra_rules_add_and_nothing_removes_the_built_ins():
    g = Gate(extra_protected=("legacy/*",))
    assert g.evaluate(["legacy/x.py"]).escalate and g.evaluate(["infra/a.tf"]).escalate


def test_escalation_is_sticky_when_decisions_combine():
    low, high = Decision(False, (), "low"), Decision(True, ("payment: x",), "high")
    c = combine(low, high, low)
    assert c.escalate and c.risk == "high" and c.reasons == ("payment: x",)


def failing(findings):
    return {f.check for f in checks.failures(findings)}


def test_tampering_deleted_loosened_skipped_and_edited_tests():
    assert failing(checks.tampering(diff("tests/test_a.py", deleted=True))) == {"test-tampering"}
    assert failing(checks.tampering(diff("tests/test_a.py", removed=["    assert x == 1"], added=["    assert x"])))
    assert failing(checks.tampering(diff("tests/test_a.py", removed=["def test_a():"])))
    assert failing(checks.tampering(diff("tests/test_a.py", added=["@pytest.mark.skip"])))
    assert failing(checks.tampering(diff("tests/test_a.py", removed=["    x = 1"], added=["    x = 2"])))
    assert failing(checks.tampering(diff("web/a.spec.ts", added=["it.skip('x', () => {})"])))


def test_adding_tests_is_fine_and_non_test_files_are_not_policed():
    assert not failing(checks.tampering(diff("tests/test_new.py", added=["def test_b():", "    assert 1"], new=True)))
    assert not failing(checks.tampering(diff("tests/test_a.py", added=["", "def test_new():", "    assert 2"])))  # pure addition
    assert not failing(checks.tampering(diff("app/users.py", removed=["    assert x"], added=["    pass"])))


def test_scope_limits():
    assert not failing([checks.scope(["a"] * 3, 10, Scope())])
    assert failing([checks.scope(["a"] * 16, 10, Scope())])
    assert failing([checks.scope(["a"], 401, Scope())])


def test_scans_look_at_added_lines_only():
    d = diff("app/cfg.py", added=["API_KEY = '" + "x" * 16 + "'"])
    assert "secret-scan" in failing(checks.scans(d))
    assert "pattern-scan" in failing(checks.scans(diff("app/x.py", added=["subprocess.run(c, shell=True)"])))
    assert "dependency-scan" in failing(checks.scans(diff("requirements.txt", added=["requests==2.32.0"])))
    assert not failing(checks.scans(diff("app/x.py", removed=["eval(x)"], added=["int(x)"])))  # removing a risk is fine


def test_red_to_green():
    from contextlib import contextmanager
    from pathlib import Path

    @contextmanager
    def base(cwd):
        yield Path("/base")

    def run(rc_base, rc_head):
        return lambda argv, cwd: (rc_base if cwd == "/base" else rc_head, "out")

    f = checks.red_to_green(["tests/test_n.py"], ["pytest"], "/wt", run(1, 0), base)
    assert f.ok
    assert not checks.red_to_green(["tests/test_n.py"], ["pytest"], "/wt", run(0, 0), base).ok  # passes without the fix
    assert not checks.red_to_green(["tests/test_n.py"], ["pytest"], "/wt", run(1, 1), base).ok  # still red with it
    assert not checks.red_to_green([], ["pytest"], "/wt", run(1, 0), base).ok  # no new test


def test_merge_brief_orders_contracts_then_tests_then_code_and_splits_into_parts():
    d = (
        diff("app/users.py", added=["x"] * 5)
        + diff("tests/test_users.py", added=["y"] * 5, new=True)
        + diff("api/openapi.yaml", added=["z"])
        + diff("README.md", added=["w"])
    )
    parts = merge_brief.reading_order(d, max_lines=6)
    flat = [p for part in parts for p, _ in part]
    assert flat == ["api/openapi.yaml", "tests/test_users.py", "app/users.py", "README.md"]
    assert len(parts) >= 2
    text = merge_brief.render("Fix 500", Decision(True, ("contract: api/openapi.yaml",), "high"), d, "ok", 1, "http://pr")
    assert "risk: *high*" in text and "Needs your eyes" in text and "Only a person can merge" in text
