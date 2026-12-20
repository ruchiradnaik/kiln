"""The shared hub's chat (PLAN_TEAM_CHAT.md C1): `chat_platform = "kiln"`. The hub's `kiln serve` keeps the team's threads in SQL
(SQLite, or Postgres with `[kiln] db_url`), reads them as its chat platform (`HubAdapter`), and serves them to each person's Kiln app:

    GET  /c/threads                          the threads this person may see, newest first
    GET  /c/messages?thread=&after=&wait=    messages after `after` (every thread's with no `thread`); long-polls up to 25 s
    POST /c/post {thread, text, project, group}
    POST /c/join {code, github}              no token: a one-time invite code for this person's token
    ...  groups, people, sections, repository invitations (team.py)

Every call but `join` carries the person's token (`Authorization: Bearer`); the author of a post is who the token says, never what the
request says. Plain HTTP is refused unless the caller is on this machine: put the hub behind a Cloudflare tunnel (`tunnel.py`) or an HTTPS
proxy. Each token gets a rate limit."""

from __future__ import annotations

import collections
import ipaddress
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import local, signin
from .db import Db, SqlChat
from .team import Refused, Team

WAIT_S = 25.0  # the longest a long poll holds
RATE = (600, 60.0)  # calls per window (s) per person: a long poll every second, and room for a busy window around it
TOKEN_ENV, URL_ENV, LOGIN_ENV = "FACTORY_HUB_TOKEN", "FACTORY_HUB_URL", "FACTORY_HUB_LOGIN"  # in the secrets file (signin.py)


def loopback(host: str) -> bool:
    host = host.strip("[]")
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def check_url(url: str) -> str:
    """A hub address a token may be sent to: https, or http on this machine."""
    u = urllib.parse.urlsplit(str(url).strip())
    if u.scheme == "https" and u.hostname or u.scheme == "http" and loopback(u.hostname or ""):
        return f"{u.scheme}://{u.netloc}{u.path.rstrip('/')}"
    raise ValueError("the hub's address must start with https:// (plain http only on this machine)")


def secure(peer: str, headers) -> bool:
    """Arrived over HTTPS (a proxy or tunnel says so), or straight from this machine."""
    proto = (headers.get("X-Forwarded-Proto") or "").lower()
    return proto == "https" or (loopback(peer) and proto in ("", "http") and not headers.get("X-Forwarded-For"))


def store(cfg) -> SqlChat:
    """The hub's chat tables: `[kiln] db_url` (Postgres), else `<state_dir>/chat.db`."""
    url = str(cfg.chat.get("db_url", "")) or f"sqlite:///{Path(cfg.state_dir).as_posix()}/chat.db"
    chat = SqlChat(Db(url), time.time)
    chat.state_dir = Path(cfg.state_dir)
    return chat


def team(cfg, audit=None) -> Team:
    from .audit import AuditLog  # noqa: PLC0415

    return Team(store(cfg), audit or AuditLog(Path(cfg.state_dir) / "audit.jsonl"), local.person(cfg))


def operator_token(cfg, t: Team | None = None, env=None) -> tuple[str, str]:
    """(hub URL, token) for the operator's own Kiln app on the hub machine, saved in the secrets file the first time."""
    import os  # noqa: PLC0415

    env = os.environ if env is None else env
    signin.load(cfg.state_dir, env)
    t = t or team(cfg)
    old = env.get(TOKEN_ENV, "") if env.get(URL_ENV, "").startswith("http://127.0.0.1") else ""
    token = t.ensure(old)
    url = f"http://127.0.0.1:{int(cfg.chat.get('port', 8090))}"
    if token != old:
        signin.save(cfg.state_dir, TOKEN_ENV, token)
        signin.save(cfg.state_dir, URL_ENV, url)
        env[TOKEN_ENV], env[URL_ENV] = token, url
    return url, token


# ---- the hub reads its own chat as Kiln's platform
class HubAdapter(local.LocalAdapter):
    """The Platform interface over the hub's chat: every person's message, addressed to Kiln or not, reaches `Service.handle`, so twins
    can pick work up here as on Slack."""

    platform = "kiln"


# ---- the HTTP API
class Limiter:
    def __init__(self, n: int, per: float, clock=time.monotonic):
        self.n, self.per, self.clock, self.seen, self.lock = (
            n,
            per,
            clock,
            collections.defaultdict(collections.deque),
            threading.Lock(),
        )

    def ok(self, who: str) -> bool:
        now = self.clock()
        with self.lock:
            q = self.seen[who]
            while q and q[0] <= now - self.per:
                q.popleft()
            if len(q) >= self.n:
                return False
            q.append(now)
            return True


def serve(t: Team, port: int = 8090, host: str = "127.0.0.1", rate=RATE, wait_s: float = WAIT_S) -> ThreadingHTTPServer:
    limit = Limiter(*rate)

    def messages(who, q):
        thread, after = q.get("thread", ""), int(q.get("after", 0) or 0)
        if thread and not local.THREAD.match(thread):
            raise ValueError("bad thread")
        wait = min(float(q.get("wait", wait_s) or 0), wait_s)
        return t.chat.wait(lambda: t.messages(who, thread, after), wait) if wait > 0 else t.messages(who, thread, after)

    def post(who, b):
        thread, text = str(b["thread"]), str(b["text"]).strip()[: local.MAX_TEXT]
        if not local.THREAD.match(thread) or not text:
            raise ValueError("a post needs a thread and some text")
        return t.post(who, thread, text, str(b.get("project", ""))[:100], str(b.get("group", ""))[:40])

    gets = {
        "me": lambda who, q: {"login": who},
        "threads": lambda who, q: t.threads(who),
        "messages": messages,
        "groups": lambda who, q: t.groups(who),
        "people": lambda who, q: t.people(),
        "sections": lambda who, q: t.sections(who),
        "access": lambda who, q: t.repo_access(who, q["group"], q["login"]),
    }
    posts = {
        "post": post,
        "group": lambda who, b: t.create_group(who, b["name"], list(b.get("repos", []))),
        "member.add": lambda who, b: t.add_member(who, str(b["group"]), str(b["login"]), str(b.get("role", "member"))),
        "member.remove": lambda who, b: t.remove_member(who, str(b["group"]), str(b["login"]), bool(b.get("repos"))),
        "repos.invite": lambda who, b: t.invite_repos(who, str(b["group"]), str(b["login"])),
        "invite": lambda who, b: _invite(t, who, str(b["email"])),
        "sections": lambda who, b: t.sections(who, list(b.get("sections", []))),
    }

    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def _reply(self, code: int, body) -> None:
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(raw)

        def _call(self, table: dict, op: str, arg) -> None:
            if not secure(self.client_address[0], self.headers):
                return self._reply(403, {"error": "the hub only answers over HTTPS (or from this machine)"})
            if op == "join" and table is posts:  # the one call without a token
                if not limit.ok(f"join:{self.client_address[0]}"):
                    return self._reply(429, {"error": "too many tries; wait a minute"})
                return self._run(lambda: dict(zip(("login", "token"), t.join(str(arg["code"]), str(arg["github"])), strict=True)))
            try:
                who = t.who(self.headers.get("Authorization", "").removeprefix("Bearer ").strip())
            except Refused:
                return self._reply(401, {"error": "unknown or revoked token"})
            if not limit.ok(who):
                return self._reply(429, {"error": "too many calls; slow down"})
            if op not in table:
                return self._reply(404, {"error": "no such call"})
            self._run(lambda: table[op](who, arg))

        def _run(self, fn) -> None:
            try:
                self._reply(200, {"result": fn()})
            except Refused as exc:
                self._reply(403, {"error": str(exc)})
            except (KeyError, TypeError, ValueError) as exc:
                self._reply(400, {"error": f"{type(exc).__name__}: {exc}"})
            except Exception as exc:  # noqa: BLE001 - a bad call must not kill the hub
                print(f"hub: call failed: {type(exc).__name__}: {exc}", file=sys.stderr)
                self._reply(500, {"error": "failed"})

        def do_GET(self):  # noqa: N802
            u = urllib.parse.urlsplit(self.path)
            if not u.path.startswith("/c/"):
                return self._reply(404, {"error": "no such call"})
            self._call(gets, u.path.removeprefix("/c/"), dict(urllib.parse.parse_qsl(u.query)))

        def do_POST(self):  # noqa: N802
            n = min(int(self.headers.get("Content-Length") or 0), 200_000)
            raw = self.rfile.read(n)
            if not self.path.startswith("/c/"):
                return self._reply(404, {"error": "no such call"})
            try:
                body = json.loads(raw or b"{}")
            except ValueError:
                return self._reply(400, {"error": "not JSON"})
            self._call(posts, self.path.removeprefix("/c/"), body if isinstance(body, dict) else {})

        def log_message(self, *a):
            pass

    return ThreadingHTTPServer((host, port), H)


def _invite(t: Team, who: str, email: str) -> dict:
    """An owner invites a new person from a group's People panel. Only the operator lets someone start work (`kiln team invite --trigger`)."""
    if who != t.operator and not any(g["role"] == "owner" for g in t.groups(who)):
        raise Refused("only a group's owner invites people")
    return {"code": t.invite(email, False, by=who), "hours": 24}


# ---- the Kiln app's side
class HubError(RuntimeError):
    pass


class HubClient:
    """What the chat window reads and writes, over HTTPS with the person's token. Same calls as SqlChat for the chat itself, so the
    window's bridge (chatwin.py) does not care which it has; `post` ignores `author`, since the hub stamps it from the token."""

    def __init__(self, url: str, token: str, opener=urllib.request.urlopen):
        self.url, self._token, self._open = check_url(url), token, opener

    def _req(self, method: str, path: str, body=None, timeout: float = 15):
        req = urllib.request.Request(self.url + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                     headers={"Authorization": f"Bearer {self._token}", "Content-Type": "application/json"})  # fmt: skip
        return _fetch(self._open, req, timeout)

    def get(self, op: str, timeout: float = 15, **q):
        return self._req("GET", f"/c/{op}?{urllib.parse.urlencode(q)}", timeout=timeout)

    def call(self, op: str, **body):
        return self._req("POST", f"/c/{op}", body)

    def me(self) -> str:
        return self.get("me")["login"]

    def threads(self, limit: int = 50) -> list[dict]:
        return self.get("threads")[:limit]

    def messages(self, thread: str, after: int = 0, wait: float = 0) -> list[dict]:
        return self.get("messages", timeout=wait + 15, thread=thread, after=after, wait=wait)

    def since(self, after: int = 0, wait: float = 0) -> list[dict]:
        return self.get("messages", timeout=wait + 15, after=after, wait=wait)

    def post(self, thread: str, author: str, text: str, kind: str = "text", project: str = "", group: str = "") -> int:
        return self.call("post", thread=thread, text=text, project=project, group=group)


def join(url: str, code: str, github: str, opener=urllib.request.urlopen) -> tuple[str, str]:
    """Spend an invite code: (login, token)."""
    url = check_url(url)
    req = urllib.request.Request(url + "/c/join", method="POST", data=json.dumps({"code": code.strip(), "github": github}).encode(),
                                 headers={"Content-Type": "application/json"})  # fmt: skip
    got = _fetch(opener, req, 15)
    return got["login"], got["token"]


def _fetch(opener, req, timeout: float):
    try:
        with opener(req, timeout=timeout) as r:
            return json.loads(r.read())["result"]
    except urllib.error.HTTPError as e:
        try:
            why = json.loads(e.read()).get("error", "")
        except ValueError:
            why = ""
        raise HubError(why or f"the hub answered {e.code}") from None
