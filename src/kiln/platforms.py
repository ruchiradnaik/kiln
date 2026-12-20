"""Chat platform by config: `chat_platform = "gchat" | "slack" | "teams" | "local" | "kiln"` and a table of the same name in kiln.toml. Everything else in the
factory talks to the `Platform` this returns. Secrets come from the environment (saved by the setup UI), never from the toml."""

from __future__ import annotations

import json
import os
from pathlib import Path

from . import config, gchat, hub, local, onboard, signin, slack, teams
from .chat import Platform

PATHS = {"gchat": "/chat", "slack": "/slack/events", "teams": "/api/messages", "local": "", "kiln": "/c/"}
# the secrets each platform needs, by environment variable name (gchat's webhook variables are named in [gchat.webhooks])
SECRETS = {
    "gchat": (),
    "slack": ("FACTORY_SLACK_SIGNING_SECRET", "FACTORY_SLACK_BOT_TOKEN"),
    "teams": ("FACTORY_TEAMS_APP_PASSWORD",),
    "local": (),
    "kiln": (),
}


def _need(env, name: str, where: str) -> str:
    if not env.get(name):
        raise config.ConfigError(f"{where}: the environment variable {name} is not set")
    return env[name]


def build(cfg: config.Config, env=None) -> Platform:
    env = os.environ if env is None else env
    name, c, logs = cfg.chat_platform, cfg.chat, Path(cfg.state_dir) / "threads"
    port, host = int(c.get("port", 8080)), c.get("host", "127.0.0.1")
    get: dict = {}
    public = str(c.get("public_url", "")).rstrip("/")  # the hub's own https URL (T12); a tunnel only for testing and self-hosting
    if name == "gchat":
        sa = env.get("FACTORY_GCHAT_SERVICE_ACCOUNT", "")
        hooks = {} if sa else {s: _need(env, var, f"[gchat.webhooks] {s}") for s, var in c.get("webhooks", {}).items()}
        if not c.get("audience"):
            raise config.ConfigError(
                "[gchat] audience (the Google Cloud project number of the Chat app) is required to verify requests"
            )
        verify = gchat.Jwks(c.get("jwks_url", gchat.CHAT_JWKS)).verifier(
            audience=str(c["audience"]), issuer=c.get("issuer", gchat.CHAT_ISSUER), email=c.get("email", "")
        )
        try:
            adapter = gchat.ChatApiAdapter(json.loads(sa), logs) if sa else gchat.GChatAdapter(hooks, logs)
        except ValueError:
            raise config.ConfigError("FACTORY_GCHAT_SERVICE_ACCOUNT is not a service account key (JSON)") from None
        http = gchat.make_http(verify)
        ops = c.get("ops_space", "")
        sched = lambda n: f"{ops}/sched-{n}" if ops else ""  # noqa: E731
    elif name == "slack":
        oauth = bool(env.get("FACTORY_SLACK_CLIENT_ID"))  # installed with "Add to Slack": the bot token arrives at /slack/oauth
        adapter = slack.SlackAdapter(
            env.get("FACTORY_SLACK_BOT_TOKEN", "") if oauth else _need(env, "FACTORY_SLACK_BOT_TOKEN", "[slack]"), logs
        )
        http = slack.make_http(_need(env, "FACTORY_SLACK_SIGNING_SECRET", "[slack]"), adapter)
        if oauth:
            if not public:
                raise config.ConfigError("[slack] public_url is required for the Add to Slack install")

            def installed(q, adapter=adapter):
                def save(n, v):
                    signin.save(cfg.state_dir, n, v)
                    adapter.token = v

                return onboard.slack_oauth(q, env, public, slack._api, save)

            get["/slack/oauth"] = installed
        ops = c.get("ops_channel", "")
        sched = lambda n: f"{ops}/sched-{n}" if ops else ""  # noqa: E731
    elif name == "teams":
        if not (c.get("app_id") and c.get("tenant_id")):
            raise config.ConfigError("[teams] app_id and tenant_id are required")
        adapter = teams.TeamsAdapter(c["app_id"], _need(env, "FACTORY_TEAMS_APP_PASSWORD", "[teams]"), c["tenant_id"], logs)
        http = teams.make_http(c["app_id"], adapter)
        ops = c.get("ops_conversation", "")
        sched = lambda n: f"{ops}/sched-{n}" if ops else ""  # noqa: E731
    elif name == "local":
        local.person(cfg)  # nobody named: refuse at start, not at the first message
        adapter = local.LocalAdapter(local.store(cfg.state_dir))
        http = None  # nothing listens: the Kiln app and `kiln serve` share the chat tables (local.py)
        sched = lambda n: f"local/sched-{n}"  # noqa: E731
    elif name == "kiln":  # the shared hub (hub.py): its chat API is served by `kiln serve` next to the platform loop
        local.person(cfg)  # the operator
        port = int(c.get("port", 8090))
        adapter = hub.HubAdapter(hub.store(cfg))
        http = None
        sched = lambda n: f"kiln/sched-{n}"  # noqa: E731
    else:
        raise config.ConfigError(f"chat_platform {name!r} is not one of {sorted(PATHS)}")
    return Platform(name, PATHS[name], adapter, http, sched, port, host, get)
