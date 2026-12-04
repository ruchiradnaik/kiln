"""The setup page's backend: the same Api the browser calls, with the commands faked."""

import json
import urllib.error
import urllib.request

import pytest

from softwarefactory import config, signin, webui, wizard


class FakeJob:
    def __init__(self, argv, env, **kw):
        self.argv, self.kw, self.running, self.code, self.lines = argv, kw, True, None, []
        if kw.get("on_line"):
            self.lines.append(kw["on_line"]("Your token: sk-ant-oat01-abcDEF_123-xyz"))


def api(tmp_path, **kw):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    kw.setdefault("env", {"CODEX_HOME": str(tmp_path / "nocodex")})
    return webui.Api(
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


def test_the_server_needs_the_run_token_and_a_local_host_name(tmp_path):
    import threading

    server, url = webui.make_server(api(tmp_path))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base, token = url.split("/?t=")
    try:
        assert b"Factory setup" in urllib.request.urlopen(url).read()
        for req in (urllib.request.Request(base + "/"), urllib.request.Request(base + "/api/status"),
                    urllib.request.Request(base + "/api/start", b"{}", {"X-Token": "wrong"}),
                    urllib.request.Request(base + "/api/status", headers={"X-Token": token, "Host": "evil.example"})):  # fmt: skip
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(req)
            assert e.value.code in (403, 404)
        s = json.load(urllib.request.urlopen(urllib.request.Request(base + "/api/status", headers={"X-Token": token})))
        assert s["config_exists"] is False and "checks" in s
    finally:
        server.shutdown()
