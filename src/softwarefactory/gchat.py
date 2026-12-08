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
import sys
import time
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

from . import net
from .chat import LoggedAdapter, Message

CHAT_ISSUER = "chat@system.gserviceaccount.com"
CHAT_JWKS = "https://www.googleapis.com/service_accounts/v1/jwk/" + CHAT_ISSUER
_SHA256 = bytes.fromhex("3031300d060960864801650304020105000420")  # DigestInfo prefix for SHA-256 (RFC 8017)
MAX_TEXT = 3500  # a Chat message holds 4096 characters
# Top-level messages of a space are one conversation, answered top-level, so people talk with the factory in the chat itself.
# shortcut: one open task per space for top-level requests (a second waits for the first); work in a thread for parallel tasks.
MAIN = "main"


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
        key = next((k for k in jwks["keys"] if k.get("kid") == header.get("kid")), None)
        if key is None:
            raise AuthError("not signed by a Google Chat key (an add-on style app signs with another account)")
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
            raise AuthError(
                f"wrong issuer or audience: got iss={claims.get('iss')!r} aud={aud!r}, want {issuer!r} and {audience!r}"
            )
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
        with net.urlopen(url, timeout=10) as r:  # noqa: S310 - a fixed https URL from config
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
    in_thread = str((msg.get("thread") or {}).get("name", "")).rsplit("/", 1)[-1] if msg.get("threadReply") else ""
    thread = in_thread or MAIN
    text = f"@factory {msg['argumentText'].strip()}".strip() if "argumentText" in msg else str(msg.get("text", ""))
    if not (channel and thread and text.strip()):
        return None
    return Message("gchat", channel, thread, sender.get("email") or sender.get("name", ""), text, sender.get("type") == "BOT")


def thread_ref(channel: str, thread: str) -> dict:
    """A thread Chat gave us goes by its name; one the factory made up (the ops space's `sched-*` threads) goes by threadKey, which Chat
    turns into a thread on the first post and reuses after. Chat rejects a made-up thread name with 400."""
    if thread.startswith("sched-"):
        return {"threadKey": thread}
    return {"name": f"spaces/{channel}/threads/{thread}"}


def _post_json(url: str, payload: dict) -> None:
    req = urllib.request.Request(url, json.dumps(payload).encode(), {"Content-Type": "application/json; charset=UTF-8"})
    with net.urlopen(req, timeout=15):  # noqa: S310 - the operator's webhook URL
        pass


class GChatAdapter(LoggedAdapter):
    platform = "gchat"

    def __init__(self, webhooks: dict[str, str], log_dir: str | Path, post: Callable[[str, dict], None] = _post_json):
        super().__init__(log_dir)
        self.webhooks, self._post = webhooks, post

    def post(self, channel: str, thread: str, text: str) -> None:
        url = self.webhooks.get(channel)
        if not url:
            raise KeyError(f"no webhook configured for space {channel}")
        sep = "&" if "?" in url else "?"
        text = text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n[cut]"
        if thread == MAIN:
            self._post(url, {"text": text})
        else:
            self._post(
                f"{url}{sep}messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD",
                {"text": text, "thread": thread_ref(channel, thread)},
            )
        self.record(Message("gchat", channel, thread, "factory", text, True))


# ---- posting through the Chat API with a service account (PLAN_TWIN.md phase 4): no webhook per space
TOKEN_URL = "https://oauth2.googleapis.com/token"
CHAT_API = "https://chat.googleapis.com/v1/"
CHAT_SCOPE = "https://www.googleapis.com/auth/chat.bot"


def _der(data: bytes, i: int) -> tuple[int, int, int]:
    """(tag, start of content, end of content) of the DER element at i."""
    tag, n = data[i], data[i + 1]
    i += 2
    if n & 0x80:
        k = n & 0x7F
        n, i = int.from_bytes(data[i : i + k], "big"), i + k
    return tag, i, i + n


def _rsa_key(pem: str) -> tuple[int, int]:
    """(n, d) from a PKCS#8 PEM private key, as in a Google service account file."""
    body = "".join(ln for ln in pem.strip().splitlines() if not ln.startswith("-----"))
    der = base64.b64decode(body)
    _, i, _ = _der(der, 0)  # PrivateKeyInfo
    _, _, i = _der(der, i)  # version
    _, _, i = _der(der, i)  # algorithm
    _, i, _ = _der(der, i)  # privateKey OCTET STRING
    _, i, _ = _der(der, i)  # RSAPrivateKey SEQUENCE
    ints = []
    for _ in range(4):  # version, n, e, d
        _, s, e = _der(der, i)
        ints.append(int.from_bytes(der[s:e], "big"))
        i = e
    return ints[1], ints[3]


def rs256_sign(pem: str, data: bytes) -> bytes:
    """RSASSA-PKCS1-v1_5 with SHA-256 (RFC 8017), the standard library only."""
    n, d = _rsa_key(pem)
    k = (n.bit_length() + 7) // 8
    t = _SHA256 + hashlib.sha256(data).digest()
    em = b"\x00\x01" + b"\xff" * (k - len(t) - 3) + b"\x00" + t
    return pow(int.from_bytes(em, "big"), d, n).to_bytes(k, "big")


def _jwt(sa: dict, now: float) -> str:
    enc = lambda o: base64.urlsafe_b64encode(json.dumps(o, separators=(",", ":")).encode()).rstrip(b"=").decode()  # noqa: E731
    head = enc({"alg": "RS256", "typ": "JWT", "kid": sa.get("private_key_id", "")})
    claims = enc({"iss": sa["client_email"], "scope": CHAT_SCOPE, "aud": TOKEN_URL, "iat": int(now), "exp": int(now) + 3600})
    sig = rs256_sign(sa["private_key"], f"{head}.{claims}".encode())
    return f"{head}.{claims}." + base64.urlsafe_b64encode(sig).rstrip(b"=").decode()


def _http_json(url: str, data: bytes, headers: dict) -> dict:
    with net.urlopen(urllib.request.Request(url, data, headers), timeout=15) as r:  # noqa: S310 - fixed Google https URLs
        return json.load(r)


class ChatApiAdapter(LoggedAdapter):
    """Posts as the Chat app itself (spaces.messages.create, scope chat.bot) into any space the app is in, in the right thread."""

    platform = "gchat"

    def __init__(self, service_account: dict, log_dir: str | Path, http=_http_json, clock=time.time):
        super().__init__(log_dir)
        self.sa, self._http, self._clock, self._cached = service_account, http, clock, ("", 0.0)

    def _token(self) -> str:
        tok, until = self._cached
        if not tok or self._clock() > until - 60:
            grant = {"grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer", "assertion": _jwt(self.sa, self._clock())}
            out = self._http(
                TOKEN_URL, urllib.parse.urlencode(grant).encode(), {"Content-Type": "application/x-www-form-urlencoded"}
            )
            self._cached = tok, until = out["access_token"], self._clock() + float(out.get("expires_in", 3600))
        return tok

    def post(self, channel: str, thread: str, text: str) -> None:
        text = text if len(text) <= MAX_TEXT else text[:MAX_TEXT] + "\n[cut]"
        body: dict = {"text": text}
        url = f"{CHAT_API}spaces/{channel}/messages"
        if thread != MAIN:
            body["thread"] = thread_ref(channel, thread)
            url += "?messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"
        self._http(
            url, json.dumps(body).encode(), {"Authorization": f"Bearer {self._token()}", "Content-Type": "application/json"}
        )
        self.record(Message("gchat", channel, thread, "factory", text, True))


def make_http(verify: Callable[[str], dict]):
    """The `Platform.http` of Google Chat: every request must carry a Google-signed token before anything is read."""

    def http(headers: dict, body: bytes):
        try:
            verify(headers.get("authorization", ""))
            return 200, b"{}", parse_event(json.loads(body))
        except AuthError as exc:  # say why, or a wrong audience setting in the Chat app config is invisible
            print(f"gchat: rejected a request: {exc}", file=sys.stderr, flush=True)
            return 401, b"{}", None
        except ValueError:
            return 400, b"{}", None

    return http
