"""`render` (the factory.toml text) and `checks`; the questions are asked in the desktop wizard (test_desktop.py)."""

from softwarefactory import config, signin, wizard

NONE = lambda name: None  # noqa: E731 - nothing is installed
REPO = {"name": "api", "path": ".", "description": "the users API", "test_command": "pytest -q"}


def load(tmp_path, **answers):
    f = tmp_path / "factory.toml"
    f.write_text(wizard.render({"triggerers": ["me@x.io"], "repos": [REPO], "reviewer": "codex", **answers}))
    return config.load(f), f.read_text()


def test_gchat_config_loads_and_the_webhook_url_is_not_in_it(tmp_path):
    cfg, text = load(tmp_path, platform="gchat", chat={"audience": "123", "port": 8090, "space": "AAAA"}, retro=True)
    assert cfg.chat_platform == "gchat" and cfg.chat["audience"] == "123" and cfg.chat["port"] == 8090
    assert cfg.chat["webhooks"] == {"AAAA": "FACTORY_WEBHOOK_AAAA"} and cfg.chat["ops_space"] == "AAAA"
    assert cfg.registry()["api"].test_command == ("pytest", "-q") and cfg.reviewer_agent == "codex"
    assert cfg.schedules[0].name == "retro" and "http" not in text


def test_slack_and_teams_tables(tmp_path):
    cfg, _ = load(tmp_path, platform="slack", chat={"channel": "C1"})
    assert cfg.chat == {"port": 8080, "ops_channel": "C1"}
    cfg, _ = load(tmp_path, platform="teams", chat={"app_id": "a", "tenant_id": "t", "port": "9"})
    assert cfg.chat == {"port": 9, "app_id": "a", "tenant_id": "t"}


def test_a_machine_with_nothing_installed_is_reported_not_crashed():
    found = dict((what.split(":")[0].split(" ")[0], ok) for ok, what in wizard.checks({}, NONE, lambda *a, **k: None))
    assert found == {"git": False, "gh,": False, "sandbox": False, "Claude": False}


def test_only_the_subscription_token_is_ever_loaded_from_the_secrets_file(tmp_path):
    (tmp_path / "sign-in.env").write_text("ANTHROPIC_API_KEY=sk-api\nOPENAI_API_KEY=sk-oai\nCLAUDE_CODE_OAUTH_TOKEN=t\n")
    env = {}
    signin.load(tmp_path, env)
    assert env == {"CLAUDE_CODE_OAUTH_TOKEN": "t"}
    signin.load(tmp_path, env2 := {"CLAUDE_CODE_OAUTH_TOKEN": "already"})
    assert env2["CLAUDE_CODE_OAUTH_TOKEN"] == "already"
