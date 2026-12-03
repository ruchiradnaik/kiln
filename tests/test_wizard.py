"""The setup wizard: scripted answers in, a factory.toml that the real loader accepts out."""

from softwarefactory import config, signin, wizard


def script(*answers):
    it = iter(answers)
    return lambda prompt: next(it)


NONE = lambda name: None  # noqa: E731 - nothing is installed
ENV = {"CODEX_HOME": "/nonexistent"}


def go(tmp_path, *answers, env=None, build=None, existing=False, secret=lambda p: "", which=NONE, execute=None):
    tmp_path.mkdir(exist_ok=True)
    out = tmp_path / "factory.toml"
    if existing:
        out.write_text("old")
    said = []
    rc = wizard.run(
        script(*answers), said.append, out, env or ENV, which, execute or (lambda *a, **k: None), build or (lambda: 0), secret
    )
    return rc, out, "\n".join(said)


def test_a_solo_install_writes_a_config_the_loader_accepts(tmp_path):
    (tmp_path / "api").mkdir()
    rc, out, said = go(
        tmp_path,
        "solo",
        "me@example.com",
        str(tmp_path / "api"),
        "api",
        "the users API",
        "pytest -q",
        "n",
        "y",
        "123456",
        "8090",
        "AAAA",
        "n",
    )
    assert rc == 0
    cfg = config.load(out)
    assert (
        cfg.triggerers == ("me@example.com",)
        and cfg.reviewer_agent == "codex"
        and cfg.gchat["audience"] == "123456"
        and cfg.gchat["port"] == 8090
    )
    assert cfg.registry()["api"].description == "the users API" and cfg.registry()["api"].test_command == ("pytest", "-q")
    assert cfg.gchat["webhooks"] == {"AAAA": "FACTORY_WEBHOOK_AAAA"} and cfg.schedules == ()
    assert "export FACTORY_WEBHOOK_AAAA" in said and "no Codex login found" in said and "codex login" in said
    assert "http" not in out.read_text()  # the webhook URL never goes in the file


def test_a_team_install_takes_several_people_and_repos_and_a_weekly_retro(tmp_path):
    rc, out, _ = go(
        tmp_path,
        "team",
        "a@x.io, b@x.io",
        ".",
        "api",
        "API",
        "",
        "y",
        "../web",
        "web",
        "the web app",
        "npm test",
        "n",
        "n",
        "999",
        "",
        "",
        "y",
        "n",
    )
    cfg = config.load(out)
    assert (
        rc == 0
        and cfg.triggerers == ("a@x.io", "b@x.io")
        and set(cfg.registry()) == {"api", "web"}
        and cfg.reviewer_agent == "claude"
    )
    assert cfg.schedules[0].name == "retro" and cfg.schedules[0].repo == "api" and cfg.gchat["port"] == 8080


def test_it_never_overwrites_a_config_without_being_told_to_and_needs_the_basics(tmp_path):
    rc, out, said = go(tmp_path / "a", "n", existing=True)
    assert rc == 1 and out.read_text() == "old" and "Left it as it was" in said
    rc, out, said = go(tmp_path / "b", "solo", "", ".", "x", "", "", "n")  # no email
    assert rc == 1 and not out.exists() and "at least one email" in said


def test_a_machine_with_nothing_installed_is_reported_not_crashed():
    found = dict((what.split(":")[0].split(" ")[0], ok) for ok, what in wizard.checks({}, NONE, lambda *a, **k: None))
    assert found == {"git": False, "gh,": False, "sandbox": False, "Claude": False}


def test_the_claude_token_is_saved_privately_and_never_in_the_config(tmp_path):
    ans = ("solo", "me@x.io", ".", "r", "", "", "n", "n", "1", "", "", "n")
    rc, out, said = go(tmp_path / "t", *ans, secret=lambda p: "sk-ant-oat01-secret-token")
    f = tmp_path / "t" / ".factory-state" / "sign-in.env"
    assert (
        rc == 0
        and f.read_text() == "CLAUDE_CODE_OAUTH_TOKEN=sk-ant-oat01-secret-token\n"
        and oct(f.stat().st_mode & 0o777) == "0o600"
    )
    assert "secret-token" not in out.read_text() and "secret-token" not in said and "claude setup-token" in said
    env = {}
    signin.load(f.parent, env)
    assert env == {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-secret-token"}
    signin.load(f.parent, env2 := {"CLAUDE_CODE_OAUTH_TOKEN": "already"})
    assert env2["CLAUDE_CODE_OAUTH_TOKEN"] == "already"  # an explicit variable wins
    f.write_text("ANTHROPIC_API_KEY=sk-api\nOPENAI_API_KEY=sk-oai\n")
    signin.load(f.parent, env3 := {})
    assert env3 == {}  # only the one subscription token is ever loaded


def test_codex_signs_in_through_its_own_login_when_installed_and_not_signed_in(tmp_path):
    ran = []
    ans = ("solo", "me@x.io", ".", "r", "", "", "n", "y", "1", "", "", "", "y")
    go(tmp_path / "c", *ans, which=lambda n: "/bin/codex" if n == "codex" else None, execute=lambda argv, **k: ran.append(argv))
    assert ["codex", "login"] in ran
    ran.clear()
    _, _, said = go(tmp_path / "d", *ans)  # codex not installed
    assert ["codex", "login"] not in ran and "npm install -g @openai/codex" in said
