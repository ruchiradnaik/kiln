"""Slack and Teams connectors and the config-driven platform choice. Everything is checked against requests the code signs itself."""

import hashlib
import hmac
import json
import os

import pytest

from kiln import config, platforms, signin, slack, teams
from kiln.chat import Message

SECRET = "shh"
NOW = 1_700_000_000.0


def sign(body: bytes, ts=NOW, secret=SECRET):
    sig = "v0=" + hmac.new(secret.encode(), b"v0:" + str(int(ts)).encode() + b":" + body, hashlib.sha256).hexdigest()
    return {"x-slack-request-timestamp": str(int(ts)), "x-slack-signature": sig}


@pytest.fixture
def sl(tmp_path):
    calls = []

    def api(method, token, fields):
        calls.append((method, token, fields))
        return {"user": {"profile": {"email": "ruchir@example.com"}}}

    ad = slack.SlackAdapter("xoxb-1", tmp_path, api)
    return ad, slack.make_http(SECRET, ad, now=lambda: NOW), calls


def mention(**kw):
    e = {"type": "app_mention", "user": "U1", "text": "<@UBOT> build the thing", "channel": "C1", "ts": "1700.5"}
    return json.dumps({"type": "event_callback", "event": {**e, **kw}}).encode()


def test_slack_refuses_bad_signatures_stale_requests_and_answers_the_challenge(sl):
    _, http, _ = sl
    body = mention()
    assert http(sign(body), body)[0] == 200
    assert http(sign(body, secret="other"), body)[0] == 401
    assert http(sign(body, ts=NOW - 600), body)[0] == 401
    assert http({}, body)[0] == 401
    ch = json.dumps({"type": "url_verification", "challenge": "abc"}).encode()
    assert json.loads(http(sign(ch), ch)[1]) == {"challenge": "abc"}


def test_slack_mention_becomes_a_message_with_the_senders_email_and_threads_by_ts(sl):
    _, http, _ = sl
    body = mention()
    m = http(sign(body), body)[2]
    assert m == Message("slack", "C1", "1700.5", "ruchir@example.com", "@kiln build the thing", False)
    body = mention(thread_ts="1600.1")
    assert http(sign(body), body)[2].thread == "1600.1"


def test_slack_ignores_bots_edits_retries_and_other_events(sl):
    _, http, _ = sl
    for body in (
        mention(bot_id="B1"),
        mention(subtype="message_changed"),
        mention(type="reaction_added"),
        mention(text="<@UBOT>"),
    ):
        assert http(sign(body), body)[2] is None
    body = mention()
    assert http({**sign(body), "x-slack-retry-num": "1"}, body)[2] is None
    dm = mention(type="message", channel_type="im", text="build x")
    assert http(sign(dm), dm)[2].text == "@kiln build x"


def test_slack_posts_into_the_thread_and_a_scheduled_post_starts_a_new_message(sl):
    ad, _, calls = sl
    ad.post("C1", "1700.5", "hi")
    ad.post("C1", "sched-retro", "weekly")
    assert calls[0] == ("chat.postMessage", "xoxb-1", {"channel": "C1", "text": "hi", "thread_ts": "1700.5"})
    assert "thread_ts" not in calls[1][2]
    assert [m.text for m in ad.history("C1", "1700.5")] == ["hi"]


def test_slack_falls_back_to_the_user_id_when_the_email_lookup_fails(tmp_path):
    def api(*a):
        raise OSError("missing_scope")

    assert slack.SlackAdapter("t", tmp_path, api).email_of("U9") == "U9"


def activity(**kw):
    a = {
        "type": "message",
        "text": "<at>factory</at> build x",
        "from": {"id": "29:abc", "aadObjectId": "oid-1"},
        "conversation": {"id": "19:chan@thread.tacv2;messageid=1700"},
        "serviceUrl": "https://smba.example/emea/",
    }
    return json.dumps({**a, **kw}).encode()


def test_teams_requires_a_microsoft_token_and_reads_the_activity(tmp_path):
    ad = teams.TeamsAdapter("app", "pw", "ten", tmp_path)

    def verify(h):
        if h != "Bearer good":
            raise teams.AuthError("no")

    class J:
        def verifier(self, **kw):
            assert kw == {"audience": "app", "issuer": teams.ISSUER}
            return verify

    http = teams.make_http("app", ad, J())
    assert http({"authorization": "Bearer bad"}, activity())[0] == 401
    status, _, m = http({"authorization": "Bearer good"}, activity())
    assert status == 200 and m == Message("teams", "19:chan@thread.tacv2", "1700", "oid-1", "@kiln build x", False)
    assert http({"authorization": "Bearer good"}, activity(type="conversationUpdate"))[2] is None
    assert http({"authorization": "Bearer good"}, activity(conversation={"id": "a:1"}))[2].thread == "main"
    assert ad.known() == {"19:chan@thread.tacv2": "https://smba.example/emea/", "a:1": "https://smba.example/emea/"}


def test_teams_replies_through_the_service_url_with_a_cached_token(tmp_path):
    sent, tokens = [], []
    clock = [0.0]

    def tok(*a):
        tokens.append(a)
        return {"access_token": "T", "expires_in": 3600}

    ad = teams.TeamsAdapter("app", "pw", "ten", tmp_path, tok, lambda *a: sent.append(a), lambda: clock[0])
    with pytest.raises(KeyError):
        ad.post("19:chan@thread.tacv2", "1700", "x")
    ad.remember("19:chan@thread.tacv2", "https://smba.example/emea/")
    ad.post("19:chan@thread.tacv2", "1700", "hello")
    ad.post("19:chan@thread.tacv2", "sched-retro", "weekly")
    assert sent[0][0] == "https://smba.example/emea/v3/conversations/19%3Achan%40thread.tacv2%3Bmessageid%3D1700/activities"
    assert sent[1][0].endswith("/19%3Achan%40thread.tacv2/activities") and sent[0][1:] == (
        "T",
        {"type": "message", "text": "hello"},
    )
    assert len(tokens) == 1  # one token fetch for both posts
    clock[0] = 4000
    ad.post("19:chan@thread.tacv2", "1700", "later")
    assert len(tokens) == 2


def cfg_for(tmp_path, platform, table=""):
    f = tmp_path / "f.toml"
    f.write_text(f'repo = "."\nstate_dir = "{tmp_path.as_posix()}/s"\nchat_platform = "{platform}"\n{table}')
    return config.load(f)


def test_the_platform_comes_from_config_and_its_secrets_from_the_environment(tmp_path):
    c = cfg_for(tmp_path, "slack", "[slack]\nport = 9000\nops_channel = 'C9'\n")
    with pytest.raises(config.ConfigError, match="FACTORY_SLACK_BOT_TOKEN"):
        platforms.build(c, {})
    p = platforms.build(c, {"FACTORY_SLACK_BOT_TOKEN": "x", "FACTORY_SLACK_SIGNING_SECRET": "y"})
    assert (p.name, p.path, p.port, p.ops("retro")) == ("slack", "/slack/events", 9000, "C9/sched-retro")
    c = cfg_for(tmp_path, "teams", "[teams]\napp_id = 'a'\ntenant_id = 't'\n")
    p = platforms.build(c, {"FACTORY_TEAMS_APP_PASSWORD": "pw"})
    assert (p.name, p.path, p.ops("x")) == ("teams", "/api/messages", "")
    with pytest.raises(config.ConfigError):
        platforms.build(cfg_for(tmp_path, "teams"), {"FACTORY_TEAMS_APP_PASSWORD": "pw"})
    with pytest.raises(config.ConfigError, match="chat_platform"):
        cfg_for(tmp_path, "irc")
    c = cfg_for(tmp_path, "gchat", "[gchat]\naudience = '1'\n[gchat.webhooks]\nS1 = 'FACTORY_WEBHOOK_S1'\n")
    assert platforms.build(c, {"FACTORY_WEBHOOK_S1": "https://x"}).path == "/chat"


def test_the_secrets_file_keeps_only_names_the_factory_owns(tmp_path):
    signin.save(tmp_path, "FACTORY_SLACK_BOT_TOKEN", "xoxb-1")
    signin.save(tmp_path, "CLAUDE_CODE_OAUTH_TOKEN", "tok")
    with pytest.raises(ValueError):
        signin.save(tmp_path, "OPENAI_API_KEY", "sk")
    with pytest.raises(ValueError):
        signin.save(tmp_path, "FACTORY_X", "a\nB=c")
    assert signin.saved(tmp_path) == ["CLAUDE_CODE_OAUTH_TOKEN", "FACTORY_SLACK_BOT_TOKEN"]
    env = {}
    signin.load(tmp_path, env)
    assert env == {"CLAUDE_CODE_OAUTH_TOKEN": "tok", "FACTORY_SLACK_BOT_TOKEN": "xoxb-1"}
    assert os.name == "nt" or oct((tmp_path / "sign-in.env").stat().st_mode & 0o777) == "0o600"  # Windows has no POSIX modes
