"""The host runtime: the person's own Claude Code and Codex, without Kiln's secrets, with push and merge denied."""

import json
import subprocess

import pytest

from kiln import engine, github, hostagent
from kiln.agents import AgentError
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
    r.plugin = tmp_path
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


def test_host_read_only_roles_get_no_shell_but_the_kiln_skills(tmp_path):
    seen = []
    r = hostagent.HostRunner("plan", env={}, execute=fake_exec(seen, json.dumps({"result": "{}"})))
    r.plugin = tmp_path
    r.run("plan", allowed_tools=("Read", "Grep", "Glob"), timeout_s=5, max_cost_usd=1.0, cwd=str(tmp_path))
    argv = seen[0][0]
    assert argv[argv.index("--allowed-tools") + 1] == "Read,Grep,Glob,Skill"
    assert argv[argv.index("--plugin-dir") + 1] == str(tmp_path)


def test_the_kiln_plugin_has_the_stage_skills_but_never_the_review():
    names = {p.name for p in (hostagent.HERE / "skills").iterdir() if (p / "SKILL.md").is_file()}
    assert {"work", "triage", "plan", "implement", "rework", "verify"} <= names and "review" not in names
    manifest = json.loads((hostagent.HERE / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((hostagent.HERE.parents[1] / ".claude-plugin" / "marketplace.json").read_text())
    from kiln import __version__

    assert manifest["name"] == "kiln" and manifest["version"] == __version__  # bumped with every release
    assert market["name"] == "kiln" and market["plugins"][0]["source"] == "./src/kiln"
    assert hostagent.skill_ref("implement", "verify").startswith("Use the kiln:implement, then the kiln:verify skills")


def test_setup_installs_the_kiln_plugin_from_the_marketplace_and_refreshes_it_when_already_added():
    seen = []

    def run(argv, **kw):
        seen.append(argv[2:])
        return subprocess.CompletedProcess(argv, 1 if argv[2:4] == ["marketplace", "add"] else 0, "", "")

    assert hostagent.install_skills(run) == 0
    assert seen == [
        ["marketplace", "add", "ruchiradnaik/kiln"],
        ["marketplace", "update", "kiln"],
        ["install", "kiln@kiln", "--yes"],
    ]
    listed = json.dumps([{"id": "kiln@kiln", "enabled": True}])
    assert hostagent.skills_installed(lambda *a, **k: subprocess.CompletedProcess(a, 0, listed, ""))
    assert not hostagent.skills_installed(lambda *a, **k: subprocess.CompletedProcess(a, 0, "[]", ""))


def test_host_refuses_the_home_directory(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    with pytest.raises(SandboxError):
        hostagent.HostRunner("chat", env={}).run("hi", allowed_tools=(), timeout_s=5, max_cost_usd=1.0, cwd=str(tmp_path))


def test_host_is_the_default_runtime_and_sandbox_still_works(tmp_path):
    from kiln import config

    p = tmp_path / "kiln.toml"
    p.write_text('repo = "."\n')
    cfg = config.load(p)
    assert cfg.agent_runtime == "host" and cfg.reviewer_agent == "codex"
    rev = engine.sandboxed_runner("review", cfg)
    assert isinstance(rev, hostagent.HostRunner) and rev.agent == "codex"
    assert engine.sandboxed_runner("review").agent == "codex"  # no config either: still Codex
    p.write_text('repo = "."\nreviewer_agent = "claude"\n')
    with pytest.raises(config.ConfigError, match="codex"):
        config.load(p)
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


def test_rule11_stages_share_one_session_per_task_only_in_its_worktree_and_the_review_stays_apart(tmp_path):
    from kiln.pipeline import _Audited
    from kiln.tasks import Task

    class Resuming:
        resumes = True

        def __init__(self):
            self.calls, self.session_id = [], ""

        def run(self, prompt, **kw):
            self.calls.append(kw.get("resume", None))
            self.session_id = kw.get("resume") or "S1"
            return "ok"

    class Audit:
        def append(self, *a, **k):
            pass

    wt = str(tmp_path)
    task, agent = Task(id="t", trigger={}, title="t", worktree=wt), Resuming()
    for role in ("triage", "plan", "implement", "rework"):
        _Audited(agent, Audit(), "t", role, task).run("p", allowed_tools=(), timeout_s=1, max_cost_usd=1, cwd=wt)
    assert agent.calls == ["", "S1", "S1", "S1"] and task.session == "S1"
    _Audited(agent, Audit(), "t", "review", task).run("p", allowed_tools=(), timeout_s=1, max_cost_usd=1, cwd=wt)
    assert agent.calls[-1] is None  # the blind review never resumes the builder's session
    with pytest.raises(AgentError, match="belongs to"):  # the session never runs outside its own worktree
        _Audited(agent, Audit(), "t", "rework", task).run(
            "p", allowed_tools=(), timeout_s=1, max_cost_usd=1, cwd=str(tmp_path.parent)
        )


def test_each_kind_of_work_gets_its_own_model(tmp_path):
    from kiln import config, wizard

    p = tmp_path / "kiln.toml"
    p.write_text('repo = "."\n[models]\nbuild = "opus"\nchat = "sonnet"\nreview = "gpt-5"\n')
    cfg = config.load(p)
    assert engine.sandboxed_runner("implement", cfg).model == "opus" and engine.sandboxed_runner("chat", cfg).model == "sonnet"
    assert engine.sandboxed_runner("twin", cfg).model == "sonnet" and engine.sandboxed_runner("review", cfg).model == "gpt-5"
    p.write_text('repo = "."\n[models]\nplan = "opus"\n')
    with pytest.raises(config.ConfigError, match="models"):
        config.load(p)
    text = wizard.render({"triggerers": ["a@x"], "repos": [], "models": {"build": "opus", "chat": "", "review": "gpt-5"}})
    assert "[models]" in text and 'build = "opus"' in text and "chat =" not in text
