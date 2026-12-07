"""The desktop setup wizard's backend (the Api the window calls), with the commands faked."""

import json
import re
import time

import pytest

from softwarefactory import config, desktop, signin, wizard


class FakeJob:
    def __init__(self, argv, env, **kw):
        self.argv, self.kw, self.running, self.code, self.lines = argv, kw, True, None, []
        if kw.get("on_line"):
            self.lines.append(kw["on_line"]("Your token: sk-ant-oat01-abcDEF_123-xyz"))


def api(tmp_path, **kw):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    kw.setdefault("env", {"CODEX_HOME": str(tmp_path / "nocodex")})
    return desktop.Api(
        tmp_path / "factory.toml",
        which=lambda n: f"/bin/{n}",
        execute=lambda *a, **k: type("R", (), {"returncode": 0, "stdout": ""})(),
        spawn=FakeJob,
        **kw,
    )


ANS = lambda tmp, **k: {  # noqa: E731
    "triggerers": "a@x.io, b@x.io",
    "repos": [{"path": str(tmp / "repo"), "name": "api", "description": "the API", "test_command": "pytest -q"}],
    "platform": "slack", "chat": {"port": "9000", "channel": "C1"}, "reviewer": "codex", **k,
}  # fmt: skip


def test_claude_sign_in_captures_the_token_and_never_shows_it(tmp_path):
    a = api(tmp_path)
    assert a.login({"who": "claude"})["ok"]
    assert a.jobs["claude"].argv == ["claude", "setup-token"]
    assert signin._read(a.state_dir) == {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-abcDEF_123-xyz"}
    assert "sk-ant" not in json.dumps(a.status())
    assert a.login({"who": "claude"}) == {"ok": False, "error": "claude is already running"}
    assert a.status()["claude"] is True


def test_saving_writes_a_config_the_loader_accepts_and_secrets_privately(tmp_path):
    a = api(tmp_path)
    r = a.save({"answers": ANS(tmp_path), "secrets": {"FACTORY_SLACK_BOT_TOKEN": "xoxb-1", "FACTORY_SLACK_SIGNING_SECRET": "s3"}})
    assert r["ok"], r
    cfg = config.load(tmp_path / "factory.toml")
    assert cfg.chat_platform == "slack" and cfg.chat["port"] == 9000 and cfg.triggerers == ("a@x.io", "b@x.io")
    assert "xoxb" not in (tmp_path / "factory.toml").read_text()
    assert signin.saved(a.state_dir) == ["FACTORY_SLACK_BOT_TOKEN", "FACTORY_SLACK_SIGNING_SECRET"]


def test_gchat_webhook_lands_under_the_variable_the_config_names(tmp_path):
    a = api(tmp_path)
    r = a.save(
        {
            "answers": ANS(tmp_path, platform="gchat", chat={"audience": "123", "space": "AAAA", "port": "8080"}),
            "secrets": {"webhook": "https://chat/hook"},
        }
    )
    assert r["ok"], r
    assert signin._read(a.state_dir) == {wizard.webhook_env("AAAA"): "https://chat/hook"}


def test_bad_answers_write_nothing(tmp_path):
    a = api(tmp_path)
    assert "not a git repository" in a.save({"answers": ANS(tmp_path, repos=[{"path": str(tmp_path)}])})["error"]
    assert "at least one" in a.save({"answers": ANS(tmp_path, triggerers="")})["error"]
    assert "chat_platform" in a.save({"answers": ANS(tmp_path, platform="irc")})["error"]
    assert not (tmp_path / "factory.toml").exists() and not list(tmp_path.glob("*.new"))
    assert not a.save({"answers": ANS(tmp_path), "secrets": {"OPENAI_API_KEY": "sk"}})["ok"]  # no API keys ever
    assert a.start()["error"] == "save the settings first"


def test_window_fields_split_into_config_and_secrets(tmp_path):
    body = desktop.collect("a@x.io", [{"path": str(tmp_path / "repo"), "name": "api"}, {"path": " "}], "slack",
                           {"config_token": "xoxe-cfg", "channel": "C1", "public_url": "https://hub.x"}, "9000", True, False)  # fmt: skip
    assert body["secrets"] == {"FACTORY_TUNNEL_TOKEN": ""}  # the configuration token is used once by its button, never saved
    assert (
        body["answers"]["chat"] == {"port": "9000", "channel": "C1", "public_url": "https://hub.x"}
        and len(body["answers"]["repos"]) == 1
    )
    a = api(tmp_path)
    a.env["FACTORY_SLACK_SIGNING_SECRET"] = "s3"  # saved by the Create button
    a.env["FACTORY_SLACK_CLIENT_ID"] = "c1"
    r = a.save(body)
    assert r["ok"], r
    assert (
        "xoxe" not in (tmp_path / "factory.toml").read_text()
        and 'public_url = "https://hub.x"' in (tmp_path / "factory.toml").read_text()
    )


def test_setup_has_no_web_server_and_loads_nothing_from_the_network():
    src = open(desktop.__file__).read()
    assert "http.server" not in src and "webbrowser" not in src and "socket" not in src
    html = desktop.page()
    assert "/*FONTS*/" not in html and html.count("data:font/woff2;base64,") == 3
    assert not re.search(r"(src|href)=[\"']?https?:", html)  # no script, style or font from anywhere


def test_the_bridge_saves_and_never_hands_a_secret_back(tmp_path):
    b = desktop.Bridge(api(tmp_path))
    assert set(b.platforms()) == {"gchat", "slack", "teams"}
    assert [f["key"] for f in b.platforms()["gchat"]["fields"] if f["secret"]] == ["service_account", "webhook", "tunnel"]
    key = json.dumps(
        {"client_email": "f@p.iam", "private_key": "-----BEGIN PRIVATE KEY-----\nhunter2\n-----END PRIVATE KEY-----\n"}, indent=1
    )
    r = b.save({"people": "a@x.io", "repos": [{"path": str(tmp_path / "repo"), "name": "api"}], "platform": "gchat",
                "fields": {"audience": "123", "service_account": key, "public_url": "https://hub.x"}, "port": "9000"})  # fmt: skip
    assert r["ok"], r
    assert signin.saved(b._api.state_dir) == ["FACTORY_GCHAT_SERVICE_ACCOUNT"]
    assert (
        json.loads(signin._read(b._api.state_dir)["FACTORY_GCHAT_SERVICE_ACCOUNT"])["client_email"] == "f@p.iam"
    )  # kept on one line
    assert "hunter2" not in json.dumps([b.status(), b.jobs(), b.platforms()]) + (tmp_path / "factory.toml").read_text()
    bad = b.save({"people": "a@x.io", "repos": [{"path": str(tmp_path / "repo")}], "platform": "gchat",
                  "fields": {"audience": "1", "service_account": "{not json"}, "port": "9000"})  # fmt: skip
    assert "not the JSON file" in bad["error"]


def test_sign_in_runs_in_a_wide_terminal_so_the_token_is_not_wrapped():
    job = desktop.Job(["stty", "size"], {}, use_pty=True)
    while job.running:
        time.sleep(0.05)
    assert job.lines == ["50 1000"]  # 80 columns cut the printed token in two and saved only the first part


def test_a_new_sign_in_replaces_a_stale_token_for_the_factory_started_next(tmp_path):
    env = {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-cut-short"}  # loaded at startup from an earlier, broken sign-in
    api = desktop.Api(tmp_path / "factory.toml", env=env, which=lambda c: None)
    assert api.paste_token({"token": "sk-ant-oat01-the-full-token"})["ok"]
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-the-full-token"
    assert signin._read(api.state_dir)["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-the-full-token"


def test_a_token_pasted_more_than_once_is_refused(tmp_path):
    from softwarefactory import signin

    with pytest.raises(ValueError, match="more than once"):
        signin.save(tmp_path, "CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-abc" * 3)
    signin.save(tmp_path, "CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-abc")


def test_google_chat_falls_back_to_a_webhook_when_keys_are_blocked(tmp_path):
    """Live setup: the organisation blocked service account key creation; the space webhook is the way in."""
    b = desktop.Bridge(api(tmp_path))
    r = b.save({"people": "a@x.io", "repos": [{"path": str(tmp_path / "repo"), "name": "api"}], "platform": "gchat",
                "fields": {"audience": "123", "space": "AAQAZ_8NrJw", "webhook": "https://chat.googleapis.com/v1/spaces/AAQAZ_8NrJw/messages?key=k"},
                "port": "9000"})  # fmt: skip
    assert r["ok"], r
    assert signin.saved(b._api.state_dir) == ["FACTORY_WEBHOOK_AAQAZ_8NRJW"]
    assert 'AAQAZ_8NrJw = "FACTORY_WEBHOOK_AAQAZ_8NRJW"' in (tmp_path / "factory.toml").read_text()
