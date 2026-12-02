"""Google Chat, with the standard library only. Google calls our HTTPS endpoint for every message to the app (we answer fast and work in
the background); we post back into the same thread through an incoming webhook of the space.

* Inbound: `POST /chat`. Every request carries a Google-signed JWT; `verify_jwt` checks the RS256 signature against Google's published keys,
  the issuer, the audience and the expiry before anything is parsed. Who may start work is still `triggerers` (by email).
* Outbound: one incoming-webhook URL per space, held in an environment variable named in factory.toml (the URL is a secret).
* History: Chat has no read API without a service account, so every message the service sees or posts is kept in a local thread log.

shortcut: webhooks only post into spaces they were created in (one per space), and a reply in a thread must @mention the app to reach it.
Upgrade to a service account (spaces.messages API) if either hurts."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
import sys
import time
import urllib.request
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from .chat import Message

CHAT_ISSUER = "chat@system.gserviceaccount.com"
CHAT_JWKS = "https://www.googleapis.com/service_accounts/v1/jwk/" + CHAT_ISSUER
_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")  # DigestInfo prefix for SHA-256 (RFC 8017)
MAX_BODY = 1_000_000
MAX_TEXT = 3500  # a Chat message holds 4096 characters


class AuthError(PermissionError):
    """The request was not provably from Google Chat for this app."""


def _b64(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def verify_jwt(token: str, jwks: dict, *, audience: str, issuer: str = CHAT_ISSUER, email: str = "", now=time.time) -> dict:
    """RS256 verification with Python integers: signature, issuer, audience, expiry (and the sender email for add-on style apps)."""
    try:
        h, p, s = token.split(".")
        header = json.loads(_b64(h))
        if header.get("alg") != "RS256":
            raise AuthError("unexpected algorithm")
        key = next(k for k in jwks["keys"] if k.get("kid") == header.get("kid"))
        n, e = int.from_bytes(_b64(key["n"]), "big"), int.from_bytes(_b64(key["e"]), "big")
        size, sig = (n.bit_length() + 7) // 8, _b64(s)
        if len(sig) != size:
            raise AuthError("bad signature length")
        em = pow(int.from_bytes(sig, "big"), e, n).to_bytes(size, "big")
        digest = hashlib.sha256(f"{h}.{p}".encode()).digest()
        if not hmac.compare_digest(em, b"\x00\x01" + b"\xff" * (size - 3 - len(_SHA256) - 32) + b"\x00" + _SHA256 + digest):
            raise AuthError("signature does not match")
        claims = json.loads(_b64(p))
        aud = claims.get("aud")
        if claims.get("iss") != issuer or audience not in (aud if isinstance(aud, list) else [aud]):
            raise AuthError("wrong issuer or audience")
        if float(claims.get("exp", 0)) <= now():
            raise AuthError("token expired")
        if email and claims.get("email") != email:
            raise AuthError("wrong sender")
        return claims
    except AuthError:
        raise
    except (ValueError, KeyError, StopIteration, TypeError, AttributeError):
        raise AuthError("malformed token") from None


class Jwks:
    """Google's public keys, fetched on first use and refetched hourly or when a key id is unknown."""

    def __init__(self, url: str = CHAT_JWKS, fetch: Callable[[str], dict] | None = None, clock=time.time):
        self.url, self._fetch, self._clock, self._at, self._keys = url, fetch or self._get, clock, 0.0, {"keys": []}

    @staticmethod
    def _get(url: str) -> dict:
        with urllib.request.urlopen(url, timeout=10) as r:  # noqa: S310 - a fixed https URL from config
            return json.load(r)

    def verifier(self, **kw) -> Callable[[str], dict]:
        def verify(auth_header: str) -> dict:
            if not auth_header.startswith("Bearer "):
                raise AuthError("no bearer token")
            token = auth_header[7:]
            try:
                if self._clock() - self._at > 3600:
                    self._keys, self._at = self._fetch(self.url), self._clock()
                try:
                    return verify_jwt(token, self._keys, **kw)
                except AuthError:  # maybe the keys rotated: one refetch, then the answer stands
                    self._keys, self._at = self._fetch(self.url), self._clock()
                    return verify_jwt(token, self._keys, **kw)
            except (OSError, ValueError) as exc:  # keys unreachable or unreadable: refuse, never wave through
                raise AuthError(f"could not get Google's keys: {type(exc).__name__}") from None

        return verify


def parse_event(ev: dict) -> Message | None:
    """A Chat event (HTTP-app shape or Workspace add-on shape) -> our Message. Anything but a message is ignored. In a DM or after an
    @mention, Chat gives the text without the mention as `argumentText`; it becomes `@factory <text>`, the form the commands parse."""
    payload = (ev.get("chat") or {}).get("messagePayload")
    if payload:
        msg, space = payload.get("message", {}), payload.get("space", {})
    elif ev.get("type") == "MESSAGE":
        msg, space = ev.get("message", {}), ev.get("space", {})
    else:
        return None
    sender = msg.get("sender", {})
    channel = str(space.get("name", "")).removeprefix("spaces/")
    thread = str((msg.get("thread") or {}).get("name", "")).rsplit("/", 1)[-1] or str(msg.get("name", "")).rsplit("/", 1)[-1]
    text = f"@factory {msg['argumentText'].strip()}".strip() if "argumentText" in msg else str(msg.get("text", ""))
    if not (channel and thread and text.strip()):
        return None
    return Message("gchat", channel, thread, sender.get("email") or sender.get("name", ""), text, sender.get("type") == "BOT")


def _post_json(url: str, payload: dict) -> None:
    req = urllib.request.Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json; charset=UTF-8"})
    with urllib.request.urlopen(req, timeout=15):  # noqa: S310 - the operator's webhook URL
        pass


class GChatAdapter:
    platform = "gchat"

    def __init__(self, webhooks: dict[str, str], log_dir: str | Path, post: Callable[[str, dict], None] = _post_json):
        self.webhooks, self.log_dir, self._post = webhooks, Path(log_dir), post

    def _log(self, channel: str, thread: str) -> Path:
        return self.log_dir / (re.sub(r"[^\w-]", "_", f"{channel}-{thread}") + ".jsonl")

    def record(self, m: Message) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self._log(m.channel, m.thread), "a") as f:
            f.write(json.dumps({"user": m.user, "text": m.text, "bot": m.user_is_bot}) + "\n")

    def post(self, channel: str, thread: str, text: str) -> None:
        url = self.webhooks.get(channel)
        if not url:
            raise KeyError(f"no webhook configured for space {channel}")
        sep = "&" if "?" in url else "?"
        text = text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n[cut]"
        self._post(
            f"{url}{sep}messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD",
            {"text": text, "thread": {"name": f"spaces/{channel}/threads/{thread}"}},
        )
        self.record(Message("gchat", channel, thread, "factory", text, True))

    def history(self, channel: str, thread: str) -> list[Message]:
        try:
            rows = [json.loads(x) for x in self._log(channel, thread).read_text().splitlines() if x]
        except FileNotFoundError:
            return []
        return [Message("gchat", channel, thread, r["user"], r["text"], r["bot"]) for r in rows]


def serve(
    handle: Callable[[Message], None], verify: Callable[[str], dict], adapter: GChatAdapter, port: int, host: str = "127.0.0.1"
):
    """The inbound endpoint. One worker, so tasks run one after another (shortcut: parallel tasks need a lock on the claim table's
    callers; the audit log and task store are not safe for concurrent writers). Returns the server; the caller runs `serve_forever`."""
    pool = ThreadPoolExecutor(max_workers=1)

    def work(m: Message) -> None:
        try:
            handle(m)
        except Exception as exc:  # noqa: BLE001 - never kill the worker; the person sees nothing, the operator sees stderr
            print(f"factory: handling a chat message failed: {type(exc).__name__}: {exc}", file=sys.stderr)

    class Handler(BaseHTTPRequestHandler):
        def _reply(self, code: int, body: bytes = b"{}") -> None:
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self):  # noqa: N802 - http.server's name
            n = int(self.headers.get("Content-Length") or 0)
            if self.path != "/chat" or not 0 < n <= MAX_BODY:
                return self._reply(404 if self.path != "/chat" else 413)
            body = self.rfile.read(n)
            try:
                verify(self.headers.get("Authorization", ""))
                m = parse_event(json.loads(body))
            except AuthError:
                return self._reply(401)
            except ValueError:
                return self._reply(400)
            if m:
                adapter.record(m)
                pool.submit(work, m)
            self._reply(200)

        def log_message(self, *a):  # quiet: the audit log is the record
            pass

    server = ThreadingHTTPServer((host, port), Handler)
    server.pool = pool  # the one worker: periodic jobs go through it too
    return server
