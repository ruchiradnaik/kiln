"""Slack: Events API in (HMAC-signed requests), chat.postMessage out. Not run against a real workspace yet: written from Slack's docs.

Needs a Slack app with bot scopes app_mentions:read, chat:write, users:read, users:read.email, channels:history (the always-on twin
reads channel messages and whole threads; im:history for DMs), event subscriptions for `app_mention`, `message.channels` (and `message.im`) pointing at https://<your host>/slack/events, and two secrets: the signing secret and
the bot token (FACTORY_SLACK_SIGNING_SECRET, FACTORY_SLACK_BOT_TOKEN)."""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from . import net
from .chat import LoggedAdapter, Message

API = "https://slack.com/api/"
MAX_AGE = 300  # seconds a signed request stays valid
MAX_TEXT = 3500


class AuthError(Exception):
    pass


def verify_signature(secret: str, headers: dict, body: bytes, now=time.time) -> None:
    ts, sig = headers.get("x-slack-request-timestamp", ""), headers.get("x-slack-signature", "")
    try:
        fresh = abs(now() - float(ts)) <= MAX_AGE
    except ValueError:
        fresh = False
    want = "v0=" + hmac.new(secret.encode(), b"v0:" + ts.encode() + b":" + body, hashlib.sha256).hexdigest()
    if not (secret and fresh and hmac.compare_digest(want, sig)):
        raise AuthError("bad Slack signature")


def _api(method: str, token: str, fields: dict) -> dict:
    head = (
        {"Authorization": f"Bearer {token}"} if token else {}
    )  # oauth.v2.access authenticates with the client id and secret instead
    req = urllib.request.Request(API + method, urllib.parse.urlencode(fields).encode(), head)
    with net.urlopen(req, timeout=15) as r:  # noqa: S310 - fixed https URL
        out = json.load(r)
    if not out.get("ok"):
        raise OSError(f"slack {method}: {out.get('error', 'failed')}")
    return out


class SlackAdapter(LoggedAdapter):
    platform = "slack"

    def __init__(self, token: str, log_dir: str | Path, api: Callable[[str, str, dict], dict] = _api):
        super().__init__(log_dir)
        self.token, self._api, self._emails = token, api, {}

    def post(self, channel: str, thread: str, text: str) -> None:
        text = text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n[cut]"
        f = {"channel": channel, "text": text}
        if re.fullmatch(r"\d+\.\d+", thread):  # a real Slack timestamp; scheduled posts have none and start a new message
            f["thread_ts"] = thread
        self._api("chat.postMessage", self.token, f)
        self.record(Message("slack", channel, thread, "factory", text, True))

    def history(self, channel: str, thread: str) -> list[Message]:
        """The whole thread from Slack (conversations.replies), so a twin taking a thread over sees what was said before the factory
        was in it. Falls back to the local thread log when Slack refuses (no channels:history scope, not in the channel)."""
        try:
            rows = self._api("conversations.replies", self.token, {"channel": channel, "ts": thread, "limit": 200})["messages"]
        except (OSError, KeyError, ValueError):
            return super().history(channel, thread)
        return [
            Message(
                "slack",
                channel,
                thread,
                "factory" if r.get("bot_id") else self.email_of(str(r.get("user", ""))),
                str(r.get("text", "")),
                bool(r.get("bot_id")),
            )
            for r in rows
        ]

    def email_of(self, user: str) -> str:
        """Triggerers are emails; Slack sends ids. Falls back to the id when the lookup fails (then the person is simply not a triggerer)."""
        if user not in self._emails:
            try:
                self._emails[user] = self._api("users.info", self.token, {"user": user})["user"]["profile"].get("email") or user
            except (OSError, KeyError, ValueError):
                return user
        return self._emails[user]


def make_http(secret: str, adapter: SlackAdapter, now=time.time):
    def http(headers: dict, body: bytes):
        try:
            verify_signature(secret, headers, body, now)
        except AuthError:
            return 401, b"{}", None
        try:
            ev = json.loads(body)
        except ValueError:
            return 400, b"{}", None
        if ev.get("type") == "url_verification":
            return 200, json.dumps({"challenge": ev.get("challenge", "")}).encode(), None
        if "x-slack-retry-num" in headers:  # Slack resends when we are slow; the first delivery is already being worked on
            return 200, b"{}", None
        e = ev.get("event") or {}
        dm = e.get("type") == "message" and e.get("channel_type") == "im"
        channel_msg = e.get("type") == "message" and e.get("channel_type") in ("channel", "group")
        if not (e.get("type") == "app_mention" or dm or channel_msg) or e.get("bot_id") or e.get("subtype") or not e.get("user"):
            return 200, b"{}", None
        raw = str(e.get("text", ""))
        if channel_msg and re.match(r"^\s*<@[A-Z0-9]+>", raw):
            return 200, b"{}", None  # the same message also arrives as app_mention: handle it once
        text = re.sub(r"^\s*<@[A-Z0-9]+>\s*", "", raw).strip()
        if not text:
            return 200, b"{}", None
        if channel_msg:  # not addressed to the factory: the always-on twin reads it as it is
            thread = str(e.get("thread_ts") or e.get("ts") or "")
            return 200, b"{}", Message("slack", str(e.get("channel", "")), thread, adapter.email_of(e["user"]), text, False)
        thread = str(e.get("thread_ts") or e.get("ts") or "")
        if not thread:
            return 200, b"{}", None
        return (
            200,
            b"{}",
            Message("slack", str(e.get("channel", "")), thread, adapter.email_of(e["user"]), f"@factory {text}", False),
        )

    return http
