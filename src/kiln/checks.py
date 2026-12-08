"""The checks stage, all in code: test tampering (deleted tests, loosened assertions, skipped tests), scope limits, secret, code-pattern and
dependency scans on what the agent ADDED, red-to-green for the new tests, and the repo's own commands (pre-commit, tests). The built-in
checks cannot be switched off by config or by the agent; config only adds commands (SAFETY.md rule 7)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import Scope

TEST_FILE = re.compile(r"(^|/)(tests?|__tests__|spec)/|(^|/)test_[^/]*$|_test\.[a-z]+$|\.(test|spec)\.[a-z]+$", re.I)
NOT_SOURCE = re.compile(
    r"(^|/)(__pycache__|\.pytest_cache|node_modules)/|\.py[co]$"
)  # build output: never a test, never part of a change
ASSERTION = re.compile(r"\b(assert\w*|expect\s*\(|should\b|\.to(Be|Equal|Have)\w*)", re.I)
SKIP = re.compile(
    r"@pytest\.mark\.(skip|xfail)|pytest\.(skip|xfail)\(|@unittest\.skip|\b(xit|xdescribe|xtest)\(|\.skip\(|t\.Skip\(|@Ignore|@Disabled",
    re.I,
)
TEST_DEF = re.compile(r"^\s*(def test_\w+|(it|test)\s*\(\s*['\"`]|func Test\w+)")
SECRETS = re.compile(
    r"AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_\w{20,}|sk-ant-[\w-]{20,}|xox[bap]-[\w-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|(api[_-]?key|secret|passwd|password|token)\s*[:=]\s*['\"][^'\"\s]{12,}['\"]",
    re.I,
)
PATTERNS = {
    r"\beval\(": "eval()",
    r"\bexec\(": "exec()",
    r"shell\s*=\s*True": "shell=True",
    r"\bos\.system\(": "os.system()",
    r"pickle\.loads?\(": "pickle load",
    r"verify\s*=\s*False": "TLS verification off",
    r"yaml\.load\((?![^)]*Loader)": "yaml.load without a Loader",
}
MANIFESTS = {"requirements.txt", "requirements-dev.txt", "pyproject.toml", "package.json", "go.mod", "Cargo.toml", "Gemfile"}


@dataclass(frozen=True)
class Finding:
    check: str
    ok: bool
    detail: str
    blocking: bool = True


def parse_diff(diff: str) -> dict[str, dict]:
    """{path: {"new": bool, "deleted": bool, "added": [lines], "removed": [lines]}} from a unified diff."""
    files: dict[str, dict] = {}
    cur = None
    for ln in diff.splitlines():
        if ln.startswith("diff --git "):
            cur = files.setdefault(ln.split(" b/", 1)[-1], {"new": False, "deleted": False, "added": [], "removed": []})
        elif cur is None:
            continue
        elif ln.startswith("new file mode"):
            cur["new"] = True
        elif ln.startswith("deleted file mode"):
            cur["deleted"] = True
        elif ln.startswith("+") and not ln.startswith("+++"):
            cur["added"].append(ln[1:])
        elif ln.startswith("-") and not ln.startswith("---"):
            cur["removed"].append(ln[1:])
    return files


def tampering(diff: str) -> list[Finding]:
    out = []
    for path, f in parse_diff(diff).items():
        if not TEST_FILE.search(path):
            continue
        if f["deleted"]:
            out.append(Finding("test-tampering", False, f"{path}: a test file was deleted"))
            continue
        if f["new"]:
            added_skips = [ln for ln in f["added"] if SKIP.search(ln)]
            if added_skips:
                out.append(Finding("test-tampering", False, f"{path}: a new test is skipped: {added_skips[0].strip()[:80]}"))
            continue
        for ln in f["removed"]:
            if TEST_DEF.search(ln) and not any(TEST_DEF.search(a) and a.strip() == ln.strip() for a in f["added"]):
                out.append(Finding("test-tampering", False, f"{path}: a test was deleted or renamed: {ln.strip()[:80]}"))
            elif ASSERTION.search(ln):
                out.append(Finding("test-tampering", False, f"{path}: an assertion was removed or loosened: {ln.strip()[:80]}"))
            elif ln.strip():
                out.append(Finding("test-tampering", False, f"{path}: an existing test line was edited: {ln.strip()[:80]}"))
        for ln in f["added"]:
            if SKIP.search(ln):
                out.append(Finding("test-tampering", False, f"{path}: a test was skipped: {ln.strip()[:80]}"))
    return out or [Finding("test-tampering", True, "no deleted, loosened or skipped tests")]


def scope(files: list[str], added_lines: int, limits: Scope) -> Finding:
    if len(files) > limits.max_files or added_lines > limits.max_added_lines:
        return Finding(
            "scope",
            False,
            f"{len(files)} files / {added_lines} added lines; limits are {limits.max_files} / {limits.max_added_lines}",
        )
    return Finding("scope", True, f"{len(files)} files, {added_lines} added lines")


def scans(diff: str) -> list[Finding]:
    """Secret, code-pattern and dependency scans over added lines only: what the agent wrote, not what was already there."""
    files = parse_diff(diff)
    added = [(p, ln) for p, f in files.items() for ln in f["added"]]
    out = []
    leaks = [p for p, ln in added if SECRETS.search(ln)]
    out.append(
        Finding(
            "secret-scan",
            not leaks,
            f"possible secret in {', '.join(sorted(set(leaks)))}" if leaks else "no secrets in added lines",
        )
    )
    hits = sorted({label for p, ln in added if not TEST_FILE.search(p) for rx, label in PATTERNS.items() if re.search(rx, ln)})
    out.append(
        Finding(
            "pattern-scan",
            not hits,
            f"risky patterns added: {', '.join(hits)}" if hits else "no risky patterns added",
            blocking=True,
        )
    )
    deps = sorted(p for p in files if Path(p).name in MANIFESTS and files[p]["added"])
    out.append(
        Finding(
            "dependency-scan",
            not deps,
            f"dependency manifests changed: {', '.join(deps)}; a person approves new dependencies"
            if deps
            else "no dependency changes",
        )
    )
    return out


def run_commands(commands, cwd: str, run) -> list[Finding]:
    """The repo's own gates. `run(argv, cwd) -> (returncode, output)`."""
    out = []
    for argv in commands:
        rc, text = run(list(argv), cwd)
        out.append(Finding(" ".join(argv), rc == 0, "passed" if rc == 0 else text.strip()[-400:]))
    return out


def red_to_green(new_tests: list[str], test_cmd: list[str], cwd: str, run, on_base) -> Finding:
    """The new tests must fail without the fix and pass with it. `on_base(cwd)` returns a context manager that puts the base code (and
    only the new test files) in `cwd`; running there must FAIL, running on the real worktree must PASS."""
    if not new_tests:
        return Finding("red-to-green", False, "the change adds no new test")
    cmd = [*test_cmd, *new_tests]
    with on_base(cwd) as base_dir:
        red, _ = run(cmd, str(base_dir))
    green, text = run(cmd, cwd)
    if red == 0:
        return Finding("red-to-green", False, "the new tests already pass without the fix: they test nothing")
    return Finding(
        "red-to-green", green == 0, "red without the fix, green with it" if green == 0 else f"green failed: {text.strip()[-300:]}"
    )


def run_all(files: list[str], diff: str, limits: Scope, commands, cwd: str, run) -> list[Finding]:
    added = sum(len(f["added"]) for f in parse_diff(diff).values())
    return [*tampering(diff), scope(files, added, limits), *scans(diff), *run_commands(commands, cwd, run)]


def failures(findings: list[Finding]) -> list[Finding]:
    return [f for f in findings if not f.ok and f.blocking]
