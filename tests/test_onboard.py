"""One-click chat setup (PLAN_TWIN.md phase 4): the Slack manifest and its "Add to Slack" install, the Teams registration and package, and
Google Chat posting through the Chat API with a service account (RS256 signed with the standard library)."""

import base64
import io
import json
import shutil
import subprocess
import threading
import urllib.request
import zipfile
from dataclasses import replace

import pytest

from softwarefactory import config, gchat, inbound, onboard, platforms, signin

HUB = "https://hub.example.com"


def test_the_slack_manifest_has_every_scope_and_event_at_the_hub():
    m = onboard.slack_manifest(HUB + "/")
    assert m["settings"]["event_subscriptions"]["request_url"] == HUB + "/slack/events"
    assert {"app_mention", "message.channels"} <= set(m["settings"]["event_subscriptions"]["bot_events"])
    assert "channels:history" in m["oauth_config"]["scopes"]["bot"] and m["oauth_config"]["redirect_urls"] == [
        HUB + "/slack/oauth"
    ]


def test_creating_the_slack_app_returns_its_secrets_and_a_stateful_install_link():
    seen = []

    def api(method, token, fields):
        seen.append((method, token, json.loads(fields["manifest"])))
        return {"credentials": {"client_id": "c1", "client_secret": "cs", "signing_secret": "ss"}}

    made = onboard.slack_create_app("xoxe-cfg", HUB, api)
    state = made["secrets"]["FACTORY_SLACK_OAUTH_STATE"]
    assert seen[0][:2] == ("apps.manifest.create", "xoxe-cfg") and made["secrets"]["FACTORY_SLACK_SIGNING_SECRET"] == "ss"
    assert (
        made["install_url"].startswith("https://slack.com/oauth/v2/authorize?client_id=c1")
        and f"state={state}" in made["install_url"]
    )
    assert all(signin.allowed(k) for k in made["secrets"])


def test_the_install_redirect_checks_the_state_and_stores_only_a_bot_token():
    env = {"FACTORY_SLACK_OAUTH_STATE": "s", "FACTORY_SLACK_CLIENT_ID": "c1", "FACTORY_SLACK_CLIENT_SECRET": "cs"}
    saved = {}
    api = lambda m, tok, f: {"access_token": "xoxb-new"} if f["code"] == "ok" else {"access_token": "xoxp-user"}  # noqa: E731
    assert onboard.slack_oauth({"state": "wrong", "code": "ok"}, env, HUB, api, saved.__setitem__)[0] == 400
    assert onboard.slack_oauth({"state": "s", "code": "user"}, env, HUB, api, saved.__setitem__)[0] == 502
    assert saved == {}
    assert onboard.slack_oauth({"state": "s", "code": "ok"}, env, HUB, api, saved.__setitem__)[0] == 200
    assert saved == {"FACTORY_SLACK_BOT_TOKEN": "xoxb-new"} and env["FACTORY_SLACK_BOT_TOKEN"] == "xoxb-new"


def _cfg(tmp_path, body):
    (tmp_path / "r" / ".git").mkdir(parents=True)
    (tmp_path / "factory.toml").write_text(f'repo = "r"\nchat_platform = "slack"\n[slack]\n{body}\n')
    return config.load(tmp_path / "factory.toml")


def test_a_slack_install_serves_its_redirect_on_the_hub_and_needs_no_bot_token_yet(tmp_path):
    env = {"FACTORY_SLACK_SIGNING_SECRET": "ss", "FACTORY_SLACK_CLIENT_ID": "c1", "FACTORY_SLACK_OAUTH_STATE": "s"}
    with pytest.raises(config.ConfigError, match="public_url"):
        platforms.build(_cfg(tmp_path, ""), env)
    cfg = config.load(tmp_path / "factory.toml")
    p = platforms.build(replace(cfg, chat={"public_url": HUB, "port": 0}), env)
    assert set(p.get) == {"/slack/oauth"} and p.adapter.token == ""
    server = inbound.serve(p, lambda m: None, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}"
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(url + "/slack/oauth?state=nope&code=x")  # noqa: S310 - local test server
        assert e.value.code == 400
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(url + "/elsewhere")  # noqa: S310
        assert e.value.code == 404
    finally:
        server.shutdown()


def test_the_teams_package_has_the_manifest_and_both_icons():
    z = zipfile.ZipFile(io.BytesIO(onboard.teams_package("app-1", HUB)))
    assert sorted(z.namelist()) == ["color.png", "manifest.json", "outline.png"]
    m = json.loads(z.read("manifest.json"))
    assert m["id"] == m["bots"][0]["botId"] == "app-1" and m["validDomains"] == ["hub.example.com"]
    assert z.read("color.png").startswith(b"\x89PNG")


def test_teams_registration_runs_az_in_order_and_stops_at_a_failure():
    calls = []

    def run(argv):
        calls.append(argv)
        if argv[1:4] == ["ad", "app", "create"]:
            return 0, json.dumps({"appId": "11111111-aaaa"})
        if argv[1:4] == ["ad", "app", "credential"]:
            return 0, json.dumps({"password": "pw", "tenant": "t1"})
        return 0, "{}"

    out = onboard.teams_register(run, "rg", HUB)
    assert out == {"app_id": "11111111-aaaa", "tenant_id": "t1", "secrets": {"FACTORY_TEAMS_APP_PASSWORD": "pw"}}
    bot = next(c for c in calls if c[1:3] == ["bot", "create"])
    assert bot[bot.index("--endpoint") + 1] == HUB + "/api/messages" and "SingleTenant" in bot
    assert calls[-1][1:4] == ["bot", "msteams", "create"]
    with pytest.raises(RuntimeError, match="az ad app failed"):
        onboard.teams_register(lambda argv: (1, "not logged in"), "rg", HUB)


@pytest.fixture(scope="module")
def pem():
    if not shutil.which("openssl"):
        pytest.skip("openssl is not installed")
    return subprocess.run(
        ["openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout


def test_the_standard_library_signature_verifies_with_the_public_key(pem, tmp_path):
    sig = gchat.rs256_sign(pem, b"hello")
    (tmp_path / "k.pem").write_text(pem)
    (tmp_path / "sig").write_bytes(sig)
    (tmp_path / "data").write_bytes(b"hello")
    pub = subprocess.run(
        ["openssl", "pkey", "-in", str(tmp_path / "k.pem"), "-pubout"], capture_output=True, text=True, check=True
    ).stdout
    (tmp_path / "pub.pem").write_text(pub)
    ok = subprocess.run(["openssl", "dgst", "-sha256", "-verify", str(tmp_path / "pub.pem"), "-signature", str(tmp_path / "sig"), str(tmp_path / "data")],
                        capture_output=True, text=True)  # fmt: skip
    assert ok.returncode == 0, ok.stdout + ok.stderr


def test_the_chat_api_adapter_gets_a_token_once_and_posts_into_the_thread(pem, tmp_path):
    calls = []

    def http(url, data, headers):
        calls.append((url, data, headers))
        return {"access_token": "ya29.x", "expires_in": 3600} if url == gchat.TOKEN_URL else {}

    a = gchat.ChatApiAdapter({"client_email": "f@p.iam", "private_key": pem}, tmp_path, http=http, clock=lambda: 1000.0)
    a.post("S1", "T9", "hi")
    a.post("S1", gchat.MAIN, "top")
    assert [c[0] for c in calls].count(gchat.TOKEN_URL) == 1
    url, body, head = calls[1]
    assert url.endswith("spaces/S1/messages?messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD")
    assert json.loads(body)["thread"]["name"] == "spaces/S1/threads/T9" and head["Authorization"] == "Bearer ya29.x"
    assert "thread" not in json.loads(calls[2][1]) and [m.text for m in a.history("S1", "T9")] == ["hi"]
    claims = json.loads(base64.urlsafe_b64decode(calls[0][1].split(b"assertion=")[1].split(b".")[1] + b"=="))
    assert claims["iss"] == "f@p.iam" and claims["scope"] == gchat.CHAT_SCOPE and claims["aud"] == gchat.TOKEN_URL


def test_google_chat_with_a_service_account_needs_no_webhook(tmp_path):
    (tmp_path / "r" / ".git").mkdir(parents=True)
    (tmp_path / "factory.toml").write_text('repo = "r"\n[gchat]\naudience = "1"\n[gchat.webhooks]\nS1 = "FACTORY_WEBHOOK_S1"\n')
    cfg = config.load(tmp_path / "factory.toml")
    p = platforms.build(cfg, {"FACTORY_GCHAT_SERVICE_ACCOUNT": json.dumps({"client_email": "e", "private_key": "k"})})
    assert isinstance(p.adapter, gchat.ChatApiAdapter)
    with pytest.raises(config.ConfigError, match="not a service account key"):
        platforms.build(cfg, {"FACTORY_GCHAT_SERVICE_ACCOUNT": "{oops"})
