"""Chat platform by config: `chat_platform = "gchat" | "slack" | "teams"` and a table of the same name in factory.toml. Everything else in the
factory talks to the `Platform` this returns. Secrets come from the environment (saved by the setup UI), never from the toml."""

from __future__ import annotations

import os
from pathlib import Path

from . import config, gchat, slack, teams
from .chat import Platform

PATHS = {"gchat": "/chat", "slack": "/slack/events", "teams": "/api/messages"}
# the secrets each platform needs, by environment variable name (gchat's webhook variables are named in [gchat.webhooks])
SECRETS = {
    "gchat": (),
    "slack": ("FACTORY_SLACK_SIGNING_SECRET", "FACTORY_SLACK_BOT_TOKEN"),
    "teams": ("FACTORY_TEAMS_APP_PASSWORD",),
}


def _need(env, name: str, where: str) -> str:
    if not env.get(name):
        raise config.ConfigError(f"{where}: the environment variable {name} is not set")
    return env[name]


def build(cfg: config.Config, env=None) -> Platform:
    env = os.environ if env is None else env
    name, c, logs = cfg.chat_platform, cfg.chat, Path(cfg.state_dir) / "threads"
    port, host = int(c.get("port", 8080)), c.get("host", "127.0.0.1")
    if name == "gchat":
        hooks = {s: _need(env, var, f"[gchat.webhooks] {s}") for s, var in c.get("webhooks", {}).items()}
        if not c.get("audience"):
            raise config.ConfigError(
                "[gchat] audience (the Google Cloud project number of the Chat app) is required to verify requests"
            )
        verify = gchat.Jwks(c.get("jwks_url", gchat.CHAT_JWKS)).verifier(
            audience=str(c["audience"]), issuer=c.get("issuer", gchat.CHAT_ISSUER), email=c.get("email", "")
        )
        adapter, http = gchat.GChatAdapter(hooks, logs), gchat.make_http(verify)
        ops = c.get("ops_space", "")
        sched = lambda n: f"{ops}/sched-{n}" if ops else ""  # noqa: E731
    elif name == "slack":
        adapter = slack.SlackAdapter(_need(env, "FACTORY_SLACK_BOT_TOKEN", "[slack]"), logs)
        http = slack.make_http(_need(env, "FACTORY_SLACK_SIGNING_SECRET", "[slack]"), adapter)
        ops = c.get("ops_channel", "")
        sched = lambda n: f"{ops}/sched-{n}" if ops else ""  # noqa: E731
    elif name == "teams":
        if not (c.get("app_id") and c.get("tenant_id")):
            raise config.ConfigError("[teams] app_id and tenant_id are required")
        adapter = teams.TeamsAdapter(c["app_id"], _need(env, "FACTORY_TEAMS_APP_PASSWORD", "[teams]"), c["tenant_id"], logs)
        http = teams.make_http(c["app_id"], adapter)
        ops = c.get("ops_conversation", "")
        sched = lambda n: f"{ops}/sched-{n}" if ops else ""  # noqa: E731
    else:
        raise config.ConfigError(f"chat_platform {name!r} is not one of {sorted(PATHS)}")
    return Platform(name, PATHS[name], adapter, http, sched, port, host)
