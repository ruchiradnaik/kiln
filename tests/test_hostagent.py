"""The host runtime: the person's own Claude Code and Codex, without Kiln's secrets, with push and merge denied."""

import json
import subprocess

import pytest

from kiln import engine, github, hostagent
from kiln.sandbox.runner import SandboxError


def fake_exec(seen, stdout):
    def run(argv, **kw):
        seen.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, stdout, "")

    return run


def test_host_claude_runs_in_the_worktree_without_secrets_and_cannot_push(tmp_path):
    seen = []
    env = {
        "PATH": "/bin",
        "HOME": "/h",
        "CLAUDE_CODE_OAUTH_TOKEN": "t",
        "SLACK_BOT_TOKEN": "x",
        "GH_TOKEN": "y",
        "KILN_SECRET": "z",
    }
    r = hostagent.HostRunner("implement", env=env, execute=fake_exec(seen, json.dumps({"result": "done", "session_id": "s1"})))
    assert r.run("fix it", allowed_tools=("Read",), timeout_s=5, max_cost_usd=1.0, cwd=str(tmp_path)) == "done"
    argv, kw = seen[0]
    assert kw["cwd"] == str(tmp_path) and set(kw["env"]) == {"PATH", "HOME", "CLAUDE_CODE_OAUTH_TOKEN"}
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert "Bash" in argv[argv.index("--allowed-tools") + 1].split(",")
    assert (
        "Bash(git push:*)" in argv[argv.index("--disallowed-tools") + 1]
        and "Bash(gh pr merge:*)" in argv[argv.index("--disallowed-tools") + 1]
    )
    assert r.session_id == "s1"


def test_host_read_only_roles_get_no_shell(tmp_path):
    seen = []
    r = hostagent.HostRunner("review", env={}, execute=fake_exec(seen, json.dumps({"result": "{}"})))
    r.run("review", allowed_tools=("Read", "Grep", "Glob"), timeout_s=5, max_cost_usd=1.0, cwd=str(tmp_path))
    argv = seen[0][0]
    assert argv[argv.index("--allowed-tools") + 1] == "Read,Grep,Glob"


def test_host_codex_reviews_in_its_read_only_sandbox(tmp_path):
    (tmp_path / "codex").mkdir()
    (tmp_path / "codex" / "auth.json").write_text("{}")
    wt = tmp_path / "wt"
    wt.mkdir()
    seen = []
    r = hostagent.HostRunner(
        "review", agent="codex", env={"CODEX_HOME": str(tmp_path / "codex")}, execute=fake_exec(seen, "verdict")
    )
    assert r.run("review", allowed_tools=(), timeout_s=5, max_cost_usd=1.0, cwd=str(wt)) == "verdict"
    argv = seen[0][0]
    assert argv[:2] == ["codex", "exec"] and argv[argv.index("--sandbox") + 1] == "read-only" and "--ephemeral" in argv
    assert "--dangerously-bypass-approvals-and-sandbox" not in argv


def test_host_refuses_the_home_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(SandboxError):
        hostagent.HostRunner("chat", env={}).run("hi", allowed_tools=(), timeout_s=5, max_cost_usd=1.0, cwd=str(tmp_path))


def test_host_is_the_default_runtime_and_sandbox_still_works(tmp_path):
    from kiln import config

    p = tmp_path / "kiln.toml"
    p.write_text('repo = "."\nreviewer_agent = "codex"\n')
    cfg = config.load(p)
    assert cfg.agent_runtime == "host"
    rev = engine.sandboxed_runner("review", cfg)
    assert isinstance(rev, hostagent.HostRunner) and rev.agent == "codex"
    p.write_text('repo = "."\nagent_runtime = "sandbox"\n')
    assert not isinstance(engine.sandboxed_runner("implement", config.load(p)), hostagent.HostRunner)
    p.write_text('repo = "."\nagent_runtime = "cloud"\n')
    with pytest.raises(config.ConfigError):
        config.load(p)


def test_the_pr_review_names_the_real_reviewer():
    from kiln.review import Review

    rev = Review("approve", ())
    assert github.review_body(rev, 1, "codex").startswith("**Codex review**")
    assert github.review_body(rev, 1, "claude").startswith("**Claude review**")
