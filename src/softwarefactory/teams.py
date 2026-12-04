"""Microsoft Teams: Bot Framework activities in (a Microsoft-signed JWT), replies out through the service URL the activity came from.
Not run against a real tenant yet: written from the Bot Framework docs.

Needs an Azure Bot (single-tenant) whose messaging endpoint is https://<your host>/api/messages, added to Teams. Config: the bot's
Microsoft app id (`app_id`) and tenant (`tenant_id`); secret: its client secret (FACTORY_TEAMS_APP_PASSWORD).
Shortcut: Teams does not send an email in the activity, so triggerers for Teams are Entra object ids (`aadObjectId`). Upgrade by
resolving the email through Microsoft Graph."""

from __future__ import annotations

import json
import re
import time
import urllib.parse
import urllib.request
from pathlib import Path

from .chat import LoggedAdapter, Message
from .gchat import AuthError, Jwks

KEYS = "https://login.botframework.com/v1/.well-known/keys"
ISSUER = "https://api.botframework.com"
SCOPE = "https://api.botframework.com/.default"
MAX_TEXT = 3500


def _token(tenant: str, app_id: str, password: str) -> dict:
    data = urllib.parse.urlencode(
        {"grant_type": "client_credentials", "client_id": app_id, "client_secret": password, "scope": SCOPE}
    ).encode()
    with urllib.request.urlopen(  # noqa: S310 - fixed https URL
        f"https://login.microsoftonline.com/{tenant}/oauth2/v2.0/token", data, timeout=15
    ) as r:
        return json.load(r)


def _send(url: str, token: str, payload: dict) -> None:
    req = urllib.request.Request(
        url, json.dumps(payload).encode(), {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    )
    with urllib.request.urlopen(req, timeout=15):  # noqa: S310 - the serviceUrl Teams gave us in a verified activity
        pass


def split_conversation(cid: str) -> tuple[str, str]:
    """`19:abc@thread.tacv2;messageid=1700` -> (channel, thread). A one-to-one chat has no thread: "main"."""
    chan, _, rest = cid.partition(";messageid=")
    return chan, rest or "main"


class TeamsAdapter(LoggedAdapter):
    platform = "teams"

    def __init__(self, app_id, password, tenant, log_dir, token=_token, send=_send, clock=time.time):
        super().__init__(log_dir)
        self.app_id, self.password, self.tenant = app_id, password, tenant
        self._token, self._send, self._clock, self._cached = token, send, clock, ("", 0.0)

    def _urls(self) -> Path:
        return self.log_dir / "service-urls.json"

    def remember(self, channel: str, service_url: str) -> None:
        """Replies go to the serviceUrl of the conversation; it is kept on disk so scheduled posts survive a restart."""
        self.log_dir.mkdir(parents=True, exist_ok=True)
        known = self.known()
        if known.get(channel) != service_url:
            self._urls().write_text(json.dumps({**known, channel: service_url}))

    def known(self) -> dict:
        try:
            return json.loads(self._urls().read_text())
        except (FileNotFoundError, ValueError):
            return {}

    def post(self, channel: str, thread: str, text: str) -> None:
        base = self.known().get(channel)
        if not base:
            raise KeyError(f"no Teams conversation known for {channel}: say something to the bot there first")
        tok, exp = self._cached
        if self._clock() >= exp:
            out = self._token(self.tenant, self.app_id, self.password)
            tok, exp = out["access_token"], self._clock() + int(out.get("expires_in", 3600)) - 60
            self._cached = (tok, exp)
        cid = channel + (f";messageid={thread}" if re.fullmatch(r"\d+", thread) else "")
        text = text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n[cut]"
        self._send(
            f"{base.rstrip('/')}/v3/conversations/{urllib.parse.quote(cid, safe='')}/activities",
            tok,
            {"type": "message", "text": text},
        )
        self.record(Message("teams", channel, thread, "factory", text, True))


def make_http(app_id: str, adapter: TeamsAdapter, jwks: Jwks | None = None):
    verify = (jwks or Jwks(KEYS)).verifier(audience=app_id, issuer=ISSUER)

    def http(headers: dict, body: bytes):
        try:
            verify(headers.get("authorization", ""))
            act = json.loads(body)
        except AuthError:
            return 401, b"{}", None
        except ValueError:
            return 400, b"{}", None
        if act.get("type") != "message":
            return 200, b"{}", None
        chan, thread = split_conversation(str((act.get("conversation") or {}).get("id", "")))
        text = re.sub(r"<at>.*?</at>", "", str(act.get("text", ""))).strip()
        sender = act.get("from") or {}
        if not (chan and text and act.get("serviceUrl")):
            return 200, b"{}", None
        adapter.remember(chan, act["serviceUrl"])
        return (
            200,
            b"{}",
            Message("teams", chan, thread, sender.get("aadObjectId") or sender.get("id", ""), f"@factory {text}", False),
        )

    return http
