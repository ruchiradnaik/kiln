"""One-click chat setup (PLAN_TWIN.md phase 4). What each platform needs to reach "the bot replies in a space" with the fewest clicks:

* Slack: one paste and one click. The app is created from a manifest through Slack's App Manifest API (a configuration token from
  api.slack.com/apps is the one paste), which returns the signing secret and the OAuth client; "Add to Slack" is the one click, and the
  bot token arrives at `<public_url>/slack/oauth` on the hub, which stores it.
* Teams: `az` registers the app and the Azure Bot with the Teams channel on, and the app package zip is written for the one admin-consent
  click (T13: consent unchanged).
* Google Chat: creating the Chat app stays manual, guided step by step (T11); posting goes through the Chat API with a service account
  key instead of one webhook per space.

The endpoint is the hub's own HTTPS URL (`public_url`); the Cloudflare tunnel is only for testing and self-hosted installs (T12).
Not run against real Slack, Azure or Google accounts yet: written from their docs."""

from __future__ import annotations

import io
import json
import secrets
import struct
import urllib.parse
import uuid
import zipfile
import zlib
from collections.abc import Callable

SLACK_SCOPES = ("app_mentions:read", "chat:write", "users:read", "users:read.email", "channels:history", "im:history")
SLACK_EVENTS = ("app_mention", "message.channels", "message.im")
GCHAT_STEPS = (
    "In Google Cloud console, pick or create a project and enable the Google Chat API.",
    "IAM and Admin > Service accounts: create one (no roles needed), then Keys > Add key > JSON. Paste the file's contents below. If your "
    "organisation blocks key creation (iam.managed.disableServiceAccountKeyCreation, on by default for new ones), add an incoming "
    "webhook to the space instead (Apps and integrations > Webhooks) and paste its URL; the factory then posts only into that space.",
    "Google Chat API > Configuration: app name and avatar, turn on 'Receive 1:1 messages' and 'Join spaces and group conversations'.",
    "Connection settings: HTTP endpoint URL <public_url>/chat. Authentication audience: Project Number.",
    "Visibility: the people or groups who may use it. Save, then add the app to a space and @mention it.",
    "Copy the project number (Cloud console home) into the 'Google Cloud project number' field.",
)


# ---- Slack
def slack_manifest(public_url: str, name: str = "factory") -> dict:
    base = public_url.rstrip("/")
    return {
        "display_information": {"name": name, "description": "Software factory: talk to Claude Code, twins pick up work."},
        "features": {"bot_user": {"display_name": name, "always_online": True}},
        "oauth_config": {"redirect_urls": [f"{base}/slack/oauth"], "scopes": {"bot": list(SLACK_SCOPES)}},
        "settings": {
            "event_subscriptions": {"request_url": f"{base}/slack/events", "bot_events": list(SLACK_EVENTS)},
            "org_deploy_enabled": False,
            "socket_mode_enabled": False,
            "token_rotation_enabled": False,
        },
    }


def slack_create_app(config_token: str, public_url: str, api: Callable[[str, str, dict], dict]) -> dict:
    """apps.manifest.create with the configuration token -> the secrets to save and the install URL (with a fresh OAuth `state`)."""
    out = api("apps.manifest.create", config_token, {"manifest": json.dumps(slack_manifest(public_url))})
    c = out["credentials"]
    state = secrets.token_urlsafe(24)
    return {
        "secrets": {
            "FACTORY_SLACK_SIGNING_SECRET": c["signing_secret"],
            "FACTORY_SLACK_CLIENT_ID": c["client_id"],
            "FACTORY_SLACK_CLIENT_SECRET": c["client_secret"],
            "FACTORY_SLACK_OAUTH_STATE": state,
        },
        "install_url": slack_install_url(c["client_id"], public_url, state),
    }


def slack_install_url(client_id: str, public_url: str, state: str) -> str:
    q = {
        "client_id": client_id,
        "scope": ",".join(SLACK_SCOPES),
        "redirect_uri": f"{public_url.rstrip('/')}/slack/oauth",
        "state": state,
    }
    return "https://slack.com/oauth/v2/authorize?" + urllib.parse.urlencode(q)


def slack_oauth(
    query: dict, env, public_url: str, api: Callable[[str, str, dict], dict], save: Callable[[str, str], object]
) -> tuple[int, bytes]:
    """The "Add to Slack" redirect on the hub: check the state, swap the code for the bot token, store it. Returns (status, page)."""
    want = env.get("FACTORY_SLACK_OAUTH_STATE", "")
    if not want or not secrets.compare_digest(want, str(query.get("state", ""))) or not query.get("code"):
        return 400, b"This install link is not valid. Start again from the factory setup window."
    out = api(
        "oauth.v2.access",
        "",
        {
            "client_id": env.get("FACTORY_SLACK_CLIENT_ID", ""),
            "client_secret": env.get("FACTORY_SLACK_CLIENT_SECRET", ""),
            "code": str(query["code"]),
            "redirect_uri": f"{public_url.rstrip('/')}/slack/oauth",
        },
    )
    token = out.get("access_token", "")
    if not token.startswith("xoxb-"):
        return 502, b"Slack did not return a bot token."
    save("FACTORY_SLACK_BOT_TOKEN", token)
    env["FACTORY_SLACK_BOT_TOKEN"] = token
    return 200, b"The factory is in your Slack workspace. Invite it to a channel and @mention it."


# ---- Teams
def _png(size: int, rgba: tuple[int, int, int, int]) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    row = b"\x00" + bytes(rgba) * size
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
        + chunk(b"IDAT", zlib.compress(row * size))
        + chunk(b"IEND", b"")
    )


def teams_package(app_id: str, public_url: str, name: str = "factory") -> bytes:
    """The Teams app package (manifest + the two icons) for the admin-consent upload."""
    host = urllib.parse.urlparse(public_url).hostname or ""
    manifest = {
        "$schema": "https://developer.microsoft.com/json-schemas/teams/v1.16/MicrosoftTeams.schema.json",
        "manifestVersion": "1.16",
        "version": "1.0.0",
        "id": app_id,
        "developer": {"name": name, "websiteUrl": public_url, "privacyUrl": public_url, "termsOfUseUrl": public_url},
        "name": {"short": name},
        "description": {
            "short": "Software factory",
            "full": "Talk to Claude Code from Teams; twins pick up features and bug fixes.",
        },
        "icons": {"color": "color.png", "outline": "outline.png"},
        "accentColor": "#2E7D6B",
        "bots": [{"botId": app_id, "scopes": ["team", "personal", "groupChat"], "isNotificationOnly": False}],
        "permissions": ["identity", "messageTeamMembers"],
        "validDomains": [host] if host else [],
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", json.dumps(manifest, indent=1))
        z.writestr("color.png", _png(192, (46, 125, 107, 255)))
        z.writestr("outline.png", _png(32, (255, 255, 255, 255)))
    return buf.getvalue()


def teams_register(run: Callable[[list[str]], tuple[int, str]], group: str, public_url: str, name: str = "factory") -> dict:
    """With `az` signed in: an app registration, a client secret, a single-tenant Azure Bot at <public_url>/api/messages, the Teams
    channel. Returns the config values and the secret to save. Stops at the first failing step and says which."""

    def az(*argv: str) -> dict:
        rc, out = run(["az", *argv, "--output", "json"])
        if rc != 0:
            raise RuntimeError(f"az {' '.join(argv[:2])} failed: {out.strip()[-300:]}")
        return json.loads(out or "{}")

    app = az("ad", "app", "create", "--display-name", name, "--sign-in-audience", "AzureADMyOrg")
    cred = az("ad", "app", "credential", "reset", "--id", app["appId"], "--display-name", f"{name}-{uuid.uuid4().hex[:6]}")
    bot = f"{name}-{app['appId'][:8]}"
    az("bot", "create", "--resource-group", group, "--name", bot, "--app-type", "SingleTenant", "--appid", app["appId"],
       "--tenant-id", cred["tenant"], "--endpoint", f"{public_url.rstrip('/')}/api/messages")  # fmt: skip
    az("bot", "msteams", "create", "--resource-group", group, "--name", bot)
    return {"app_id": app["appId"], "tenant_id": cred["tenant"], "secrets": {"FACTORY_TEAMS_APP_PASSWORD": cred["password"]}}
