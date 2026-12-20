"""The desktop setup wizard's backend (the Api the window calls), with the commands faked."""

import json
import os
import re
import time

import pytest

from kiln import config, desktop, hub, signin, wizard


class FakeJob:
    def __init__(self, argv, env, **kw):
        self.argv, self.kw, self.running, self.code, self.lines = argv, kw, True, None, []
        if kw.get("on_line"):
            self.lines.append(kw["on_line"]("Your token: sk-ant-oat01-abcDEF_123-xyz"))


def api(tmp_path, **kw):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    kw.setdefault("env", {"CODEX_HOME": str(tmp_path / "nocodex")})
    return desktop.Api(
        tmp_path / "kiln.toml",
        which=lambda n: f"/bin/{n}",
        execute=lambda *a, **k: type("R", (), {"returncode": 0, "stdout": ""})(),
        spawn=FakeJob,
        **kw,
    )


ANS = lambda tmp, **k: {  # noqa: E731
    "triggerers": "a@x.io, b@x.io",
    "repos": [{"path": str(tmp / "repo"), "name": "api", "description": "the API", "test_command": "pytest -q"}],
    "platform": "slack", "chat": {"port": "9000", "channel": "C1", "public_url": "https://hub.x"}, "reviewer": "codex", **k,
}  # fmt: skip


def test_claude_sign_in_captures_the_token_and_never_shows_it(tmp_path):
    a = api(tmp_path)
    assert a.login({"who": "claude"})["ok"]
    assert a.jobs["claude"].argv == ["/bin/claude", "setup-token"]  # the full path: on Windows npm installs claude as claude.cmd
    assert signin._read(a.state_dir) == {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-abcDEF_123-xyz"}
    assert "sk-ant" not in json.dumps(a.status())
    assert a.login({"who": "claude"}) == {"ok": False, "error": "claude is already running"}
    assert a.status()["claude"] is True


def test_saving_writes_a_config_the_loader_accepts_and_secrets_privately(tmp_path):
    a = api(tmp_path)
    r = a.save({"answers": ANS(tmp_path), "secrets": {"FACTORY_SLACK_BOT_TOKEN": "xoxb-1", "FACTORY_SLACK_SIGNING_SECRET": "s3"}})
    assert r["ok"], r
    cfg = config.load(tmp_path / "kiln.toml")
    assert cfg.chat_platform == "slack" and cfg.chat["port"] == 9000 and cfg.triggerers == ("a@x.io", "b@x.io")
    assert "xoxb" not in (tmp_path / "kiln.toml").read_text()
    assert signin.saved(a.state_dir) == ["FACTORY_SLACK_BOT_TOKEN", "FACTORY_SLACK_SIGNING_SECRET"]


def test_gchat_webhook_lands_under_the_variable_the_config_names(tmp_path):
    a = api(tmp_path)
    r = a.save(
        {
            "answers": ANS(
                tmp_path,
                platform="gchat",
                chat={"audience": "123", "space": "AAAA", "port": "8080", "public_url": "https://hub.x"},
            ),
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
    assert not (tmp_path / "kiln.toml").exists() and not list(tmp_path.glob("*.new"))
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
        "xoxe" not in (tmp_path / "kiln.toml").read_text()
        and 'public_url = "https://hub.x"' in (tmp_path / "kiln.toml").read_text()
    )


def test_setup_has_no_web_server_and_loads_nothing_from_the_network():
    src = open(desktop.__file__).read()
    assert "http.server" not in src and "webbrowser" not in src and "socket" not in src
    html = desktop.page()
    assert "/*FONTS*/" not in html and html.count("data:font/woff2;base64,") == 3
    assert not re.search(r"(src|href)=[\"']?https?:", html)  # no script, style or font from anywhere


def test_the_bridge_saves_and_never_hands_a_secret_back(tmp_path):
    b = desktop.Bridge(api(tmp_path))
    assert set(b.platforms()) == {"local", "kiln", "gchat", "slack", "teams"}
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
    assert "hunter2" not in json.dumps([b.status(), b.jobs(), b.platforms()]) + (tmp_path / "kiln.toml").read_text()
    bad = b.save({"people": "a@x.io", "repos": [{"path": str(tmp_path / "repo")}], "platform": "gchat",
                  "fields": {"audience": "1", "service_account": "{not json", "public_url": "https://hub.x"}, "port": "9000"})  # fmt: skip
    assert "not the JSON file" in bad["error"]


@pytest.mark.skipif(os.name == "nt", reason="no pty on Windows: sign-in runs through pipes there")
def test_sign_in_runs_in_a_wide_terminal_so_the_token_is_not_wrapped():
    job = desktop.Job(["stty", "size"], {}, use_pty=True)
    while job.running:
        time.sleep(0.05)
    assert job.lines == ["50 1000"]  # 80 columns cut the printed token in two and saved only the first part


def test_a_new_sign_in_replaces_a_stale_token_for_the_factory_started_next(tmp_path):
    env = {"CLAUDE_CODE_OAUTH_TOKEN": "sk-ant-oat01-cut-short"}  # loaded at startup from an earlier, broken sign-in
    api = desktop.Api(tmp_path / "kiln.toml", env=env, which=lambda c: None)
    assert api.paste_token({"token": "sk-ant-oat01-the-full-token"})["ok"]
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-the-full-token"
    assert signin._read(api.state_dir)["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-the-full-token"


def test_a_token_pasted_more_than_once_is_refused(tmp_path):
    from kiln import signin

    with pytest.raises(ValueError, match="more than once"):
        signin.save(tmp_path, "CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-abc" * 3)
    signin.save(tmp_path, "CLAUDE_CODE_OAUTH_TOKEN", "sk-ant-oat01-abc")


def test_google_chat_falls_back_to_a_webhook_when_keys_are_blocked(tmp_path):
    """Live setup: the organisation blocked service account key creation; the space webhook is the way in."""
    b = desktop.Bridge(api(tmp_path))
    r = b.save({"people": "a@x.io", "repos": [{"path": str(tmp_path / "repo"), "name": "api"}], "platform": "gchat",
                "fields": {"audience": "123", "public_url": "https://hub.x", "space": "AAQAZ_8NrJw", "webhook": "https://chat.googleapis.com/v1/spaces/AAQAZ_8NrJw/messages?key=k"},
                "port": "9000"})  # fmt: skip
    assert r["ok"], r
    assert signin.saved(b._api.state_dir) == ["FACTORY_WEBHOOK_AAQAZ_8NRJW"]
    assert 'AAQAZ_8NrJw = "FACTORY_WEBHOOK_AAQAZ_8NRJW"' in (tmp_path / "kiln.toml").read_text()


# ---- Save must never fail quietly, and never lose what a person wrote by hand (the first live setup: "Saved" that saved nothing)
HUB = "https://hub.x"


def gchat(tmp_path, **fields):
    return {"people": "a@x.io", "repos": [{"path": str(tmp_path / "repo"), "name": "api"}], "platform": "gchat",
            "fields": {"audience": "123", "public_url": HUB, **fields}, "port": "8080"}  # fmt: skip


def test_a_webhook_without_its_space_is_refused_at_the_space_field_not_dropped(tmp_path):
    b = desktop.Bridge(api(tmp_path))
    r = b.save(gchat(tmp_path, webhook="https://chat.googleapis.com/v1/spaces/S1/messages?key=k"))
    assert not r["ok"] and r["step"] == 3 and r["field"] == "space" and "space id" in r["error"]
    assert not (tmp_path / "kiln.toml").exists() and signin.saved(b._api.state_dir) == []


def test_google_chat_needs_a_way_to_post_unless_one_is_already_saved(tmp_path):
    b = desktop.Bridge(api(tmp_path))
    r = b.save(gchat(tmp_path, space="S1"))
    assert not r["ok"] and r["field"] == "webhook"
    b._api.env[wizard.webhook_env("S1")] = "https://chat/hook"  # saved by an earlier Save: masked fields are not shown again
    assert b.save(gchat(tmp_path, space="S1"))["ok"]


def test_every_refusal_names_the_step_and_field_to_fix(tmp_path):
    b = desktop.Bridge(api(tmp_path))
    assert b.save({**gchat(tmp_path, space="S1", webhook="h"), "people": ""})["field"] == "people"
    no_git = {**gchat(tmp_path, space="S1", webhook="h"), "repos": [{"path": str(tmp_path / "repo")}, {"path": str(tmp_path)}]}
    r = b.save(no_git)
    assert (r["step"], r["field"]) == (2, "repo:1") and "not a git repository" in r["error"]
    r = b.save(gchat(tmp_path, space="S1", webhook="h", public_url=""))
    assert (r["step"], r["field"]) == (3, "public_url")


def test_the_bridge_answers_every_call_even_when_python_raises(tmp_path):
    b = desktop.Bridge(api(tmp_path))
    b._api.save = lambda body: 1 / 0
    r = b.save(gchat(tmp_path))
    assert r == {"ok": False, "error": "ZeroDivisionError: division by zero"}
    b._api.status = lambda: {}["x"]
    assert not b.status()["ok"]


HAND = """triggerers = ["old@x.io"]
max_rework_rounds = 5
reviewer_agent = "claude"
chat_platform = "gchat"
triage_min_confidence = 0.8

[repos.api]
path = "{repo}"
description = "the API"
test_command = ["python", "-m", "pytest", "-q"]
sandbox_requirements = ["requirements-dev.txt"]

[gchat]
port = 8080
public_url = "https://hub.x"
audience = "123"
ops_space = "S1"
[gchat.webhooks]
S1 = "FACTORY_WEBHOOK_S1"
S2 = "FACTORY_WEBHOOK_S2"

[[logs]]
path = "/var/log/api.jsonl"
repo = "api"
service = "api"
threshold = 5

[[logs]]
path = "/var/log/api-worker.log"
repo = "api"

[incidents]
max_per_hour = 2
cooldown_s = 600

[[schedule]]
name = "deps"
every_hours = 24
repo = "api"
request = "Update dependencies."
"""


def test_saving_over_a_hand_written_config_keeps_what_the_window_does_not_show_and_a_backup(tmp_path):
    a = api(tmp_path, env={"FACTORY_WEBHOOK_S1": "https://chat/hook", "CODEX_HOME": str(tmp_path / "nocodex")})
    old = HAND.format(repo=(tmp_path / "repo").as_posix())
    (tmp_path / "kiln.toml").write_text(old)
    form = desktop.Bridge(a).current()
    assert (
        form["people"] == "old@x.io" and form["platform"] == "gchat" and form["reviewer"] == "codex"
    )  # Codex only, whatever was saved
    assert form["repos"] == [{"path": (tmp_path / "repo").as_posix(), "name": "api", "description": "the API",
                              "test_command": "python -m pytest -q", "log": "/var/log/api.jsonl"}]  # fmt: skip
    assert form["fields"] == {"public_url": "https://hub.x", "audience": "123", "space": "S1"} and form["port"] == "8080"
    form["people"] = "old@x.io, new@x.io"
    form["repos"][0]["log"] = "/var/log/api-v2.jsonl"
    r = desktop.Bridge(a).save(form)
    assert r["ok"], r
    assert (tmp_path / "kiln.toml.bak").read_text() == old
    cfg = config.load(tmp_path / "kiln.toml")
    assert cfg.triggerers == ("old@x.io", "new@x.io") and cfg.max_rework_rounds == 5 and cfg.triage_min_confidence == 0.8
    assert cfg.incidents_per_hour == 2 and cfg.incident_cooldown_s == 600
    res = lambda p: str((tmp_path / p).resolve())  # noqa: E731 - as the config resolves it (macOS /private/var, the Windows drive)
    assert [(s.path, s.threshold) for s in cfg.logs] == [(res("/var/log/api-v2.jsonl"), 5), (res("/var/log/api-worker.log"), 3)]
    assert [s.name for s in cfg.schedules] == ["deps"]
    text = (tmp_path / "kiln.toml").read_text()
    assert 'sandbox_requirements = ["requirements-dev.txt"]' in text and 'S2 = "FACTORY_WEBHOOK_S2"' in text


def test_a_log_file_named_in_the_window_is_watched(tmp_path):
    form = gchat(tmp_path, space="S1", webhook="h")
    form["repos"][0]["log"] = "/var/log/api.jsonl"
    assert desktop.Bridge(api(tmp_path)).save(form)["ok"]
    (src,) = config.load(tmp_path / "kiln.toml").logs
    assert (src.path, src.repo, src.threshold) == (str((tmp_path / "/var/log/api.jsonl").resolve()), "api", 3)


def test_the_config_is_the_folders_own_or_else_the_one_in_home(tmp_path):
    home, here = tmp_path / "home", tmp_path / "proj"
    here.mkdir()
    assert config.default_config({}, here, home) == str(home / ".kiln" / "kiln.toml")  # the installer and the app start here
    (here / "factory.toml").write_text("")
    assert config.default_config({}, here, home) == str(here / "factory.toml")  # from before the rename
    (here / "kiln.toml").write_text("")
    assert config.default_config({}, here, home) == str(here / "kiln.toml")
    assert config.default_config({"FACTORY_CONFIG": "/x.toml"}, here, home) == "/x.toml"


def test_the_first_save_makes_the_home_config_folder(tmp_path):
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    a = desktop.Api(tmp_path / "home" / ".kiln" / "kiln.toml", env={"CODEX_HOME": str(tmp_path / "x")}, which=lambda n: None)
    assert a.save({"answers": ANS(tmp_path)})["ok"] and (tmp_path / "home" / ".kiln" / "kiln.toml").exists()


def test_a_command_before_the_first_setup_says_to_run_setup(tmp_path, capsys):
    from kiln import cli

    assert cli.main(["-c", str(tmp_path / "kiln.toml"), "doctor"]) == 2
    err = capsys.readouterr().err
    assert "run `kiln setup`" in err and "Errno" not in err


@pytest.mark.skipif(os.name == "nt", reason="no pty on Windows")
def test_a_line_printed_just_before_exit_is_kept():
    """claude setup-token prints the token and exits at once; macOS drops pty output nobody read before the terminal closed."""
    for _ in range(20):
        job = desktop.Job(["/bin/sh", "-c", "printf sk-ant-oat01-last"], {}, use_pty=True)
        while job.running:
            time.sleep(0.01)
        assert job.lines == ["sk-ant-oat01-last"]


def test_setup_hosts_the_team_hub_and_makes_invite_codes(tmp_path):
    class Gh:
        returncode, stdout = 0, "ruchir\n"

    a = desktop.Api(tmp_path / "kiln.toml", which=lambda n: f"/bin/{n}", execute=lambda *x, **k: Gh(), spawn=FakeJob,
                    env={"CODEX_HOME": str(tmp_path / "nocodex")})  # fmt: skip
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    assert a.team_invite({"email": "f@x.io"}) == {"ok": False, "error": "Save with Team hub first, then make invite codes."}
    r = a.save({"answers": ANS(tmp_path, platform="kiln", chat={"port": "8090", "public_url": "https://hub.x", "user": ""})})
    assert r["ok"], r
    cfg = config.load(tmp_path / "kiln.toml")
    assert cfg.chat_platform == "kiln" and cfg.chat["user"] == "ruchir" and cfg.chat["port"] == 8090  # the login read from gh
    got = a.team_invite({"email": "friend@x.io", "trigger": True})
    assert got["ok"] and got["url"] == "https://hub.x" and len(got["code"]) > 10
    assert hub.team(cfg).join(got["code"], "Friend")[0]  # the code works once at the hub
    assert not a.team_invite({"email": "not-an-email"})["ok"]
    assert "kiln" in desktop.PLATFORMS and desktop.Bridge(a).platforms()["kiln"]["fields"][1]["key"] == "user"
