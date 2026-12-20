"""The shared hub (PLAN_TEAM_CHAT.md C1): who may read and post what, invites, groups and people, and what goes to GitHub and when."""

import json
import os
import threading
import time
import urllib.error
import urllib.request

import pytest

from kiln import chatwin, desktop, hub, local, signin
from kiln.audit import AuditLog
from kiln.db import Db, SqlChat
from kiln.team import INVITE_S, Refused, Team

NOW = [1000.0]


class Gh:
    """A fake `gh`: records every call; answers by the repo in it."""

    def __init__(self, answers=None):
        self.calls, self.answers = [], answers or {}

    def __call__(self, argv):
        self.calls.append(argv)
        for key, out in self.answers.items():
            if key in " ".join(argv):
                return out
        return 0, ""


@pytest.fixture
def t(tmp_path):
    NOW[0] = 1000.0
    chat = SqlChat(Db(f"sqlite:///{tmp_path}/chat.db"), lambda: NOW[0])
    team = Team(chat, AuditLog(tmp_path / "audit.jsonl"), "op", run=Gh())
    team.op_token = team.ensure()
    return team


def joined(t, github):
    return t.join(t.invite(f"{github}@x.io"), github)


def test_an_invite_code_works_once_and_for_a_day_and_only_its_hash_is_kept(t, tmp_path):
    code = t.invite("ana@x.io")
    assert t.join(code, "Ana")[0] == "ana"
    with pytest.raises(Refused, match="not valid"):
        t.join(code, "ben")  # spent
    late = t.invite("ben@x.io")
    NOW[0] += INVITE_S + 1
    with pytest.raises(Refused, match="not valid"):
        t.join(late, "ben")
    with pytest.raises(Refused, match="GitHub login"):
        t.join(t.invite("c@x.io"), "no such/login")
    raw = (tmp_path / "chat.db").read_bytes()
    assert code.encode() not in raw and t.op_token.encode() not in raw
    assert [e["event"] for e in AuditLog(tmp_path / "audit.jsonl").read()] == [
        "team.invite",
        "team.join",
        "team.invite",
        "team.invite",
    ]


def test_removing_a_person_revokes_their_token_at_once(t):
    _, tok = joined(t, "ana")
    assert t.who(tok) == "ana"
    assert t.remove("ana") and not t.remove("ana")
    with pytest.raises(Refused):
        t.who(tok)
    assert t.ensure(t.op_token) == t.op_token  # the operator's own token is kept while it is valid


def test_only_owners_change_a_groups_people_and_a_group_keeps_an_owner(t):
    joined(t, "ana"), joined(t, "ben")
    g = t.create_group("op", "Shop", ["acme/shop"])
    with pytest.raises(Refused, match="owners"):
        t.add_member("ana", g, "ben")  # not in it
    t.add_member("op", g, "ana")
    with pytest.raises(Refused, match="owners"):
        t.add_member("ana", g, "ben")  # a member, not an owner
    with pytest.raises(Refused, match="owners"):
        t.remove_member("ana", g, "op")
    with pytest.raises(Refused, match="not joined"):
        t.add_member("op", g, "zed")
    with pytest.raises(Refused, match="one owner"):
        t.remove_member("op", g, "op")
    t.add_member("op", g, "ana", "owner")
    t.add_member("ana", g, "ben")
    assert [(m["login"], m["role"]) for m in t.groups("op")[0]["members"]] == [
        ("ana", "owner"),
        ("ben", "member"),
        ("op", "owner"),
    ]
    ev = [e for e in t.audit.read() if e["event"].startswith("group.")]
    assert [(e["event"], e["actor"]["id"], e["data"].get("person")) for e in ev] == [
        ("group.create", "op", None), ("group.add", "op", "ana"), ("group.add", "op", "ana"), ("group.add", "ana", "ben")]  # fmt: skip


def test_a_member_sees_a_groups_threads_from_when_they_were_added(t):
    joined(t, "ana")
    g = t.create_group("op", "Shop", ["acme/shop"])
    t.post("op", "t1", "before ana", group=g)
    t.post("op", "h1", "to the whole hub")
    assert [x["id"] for x in t.threads("ana")] == ["h1"]  # the hub's thread, not the group she is not in
    t.add_member("op", g, "ana")
    assert {x["id"] for x in t.threads("ana")} == {"h1"}  # t1 has nothing from after she was added yet
    t.post("op", "t1", "after ana")
    assert [m["text"] for m in t.messages("ana", "t1")] == ["after ana"]
    assert {x["id"] for x in t.threads("ana")} == {"h1", "t1"}
    with pytest.raises(Refused):
        t.post("ana", "t2", "x", group="nope")  # not her group
    t.remove_member("op", g, "ana")
    assert t.messages("ana", "t1") == [] and [x["id"] for x in t.threads("ana")] == ["h1"]
    with pytest.raises(Refused, match="not your thread"):
        t.post("ana", "t1", "still here?")


def test_a_hub_wide_thread_is_seen_from_when_one_joined(t):
    t.post("op", "h1", "early")
    joined(t, "ana")
    assert t.messages("ana", "h1") == []
    t.post("op", "h1", "later")
    assert [m["text"] for m in t.messages("ana")] == ["later"]


def test_nothing_goes_to_github_until_the_owner_presses_invite_and_then_only_push(t):
    gh = t.run = Gh({"acme/locked": (1, "HTTP 403"), "PUT repos/acme/shop": (0, '{"id": 77}'), "PUT repos/acme/docs": (0, "")})
    joined(t, "Ana")
    g = t.create_group("op", "Shop", ["acme/shop", "acme/docs", "acme/locked"])
    t.add_member("op", g, "ana")
    assert gh.calls == []  # adding someone asks GitHub nothing
    assert [r["state"] for r in t.repo_access("op", g, "ana")] == ["none", "none", "none"] and gh.calls == []
    with pytest.raises(Refused):
        t.invite_repos("ana", g, "ana")  # a member cannot
    out = t.invite_repos("op", g, "ana")
    assert gh.calls == [["gh", "api", "-X", "PUT", f"repos/{r}/collaborators/Ana", "-f", "permission=push"]
                        for r in ("acme/shop", "acme/docs", "acme/locked")]  # fmt: skip
    assert [(o["repo"], o["state"], o["link"]) for o in out] == [
        ("acme/shop", "invited", ""), ("acme/docs", "has_access", ""),
        ("acme/locked", "needs_admin", "https://github.com/acme/locked/settings/access")]  # fmt: skip
    gh.answers = {"repos/acme/shop/collaborators/Ana": (0, "")}  # she accepted
    assert t.repo_access("op", g, "ana")[0]["state"] == "has_access"
    ev = [e for e in t.audit.read() if e["event"] == "group.repos_invited"]
    assert ev[0]["actor"]["id"] == "op" and ev[0]["data"]["result"]["acme/locked"] == "needs_admin"


def test_removal_keeps_repo_access_unless_asked_and_then_only_what_kiln_gave(t):
    gh = t.run = Gh({"PUT repos/acme/shop": (0, '{"id": 77}'), "PUT repos/acme/docs": (0, "")})
    joined(t, "ana"), joined(t, "ben")
    g = t.create_group("op", "Shop", ["acme/shop", "acme/docs"])
    t.add_member("op", g, "ana"), t.add_member("op", g, "ben")
    t.invite_repos("op", g, "ana"), t.invite_repos("op", g, "ben")
    gh.calls.clear()
    assert t.remove_member("op", g, "ana") == [] and gh.calls == []  # access kept
    assert t.remove_member("op", g, "ben", repos=True) == [{"repo": "acme/shop", "removed": True}]
    assert gh.calls == [["gh", "api", "-X", "DELETE", "repos/acme/shop/invitations/77"]]  # not acme/docs: she had it before Kiln


def test_sections_are_each_persons_own(t):
    joined(t, "ana")
    t.sections("ana", [{"name": "Work", "groups": ["g1"]}])
    assert t.sections("ana") == [{"name": "Work", "groups": ["g1"]}] and t.sections("op") == []


# ---- the HTTP API
@pytest.fixture
def api(t):
    server = hub.serve(t, 0, rate=(40, 60.0), wait_s=2)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield t, f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


def call(base, method, path, body=None, tok="", headers=None):
    req = urllib.request.Request(base + path, method=method, data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Authorization": f"Bearer {tok}", **(headers or {})})  # fmt: skip
    try:
        return 200, json.load(urllib.request.urlopen(req, timeout=10))["result"]
    except urllib.error.HTTPError as e:
        return e.code, json.load(e)


def test_the_author_is_who_the_token_says_and_bad_or_revoked_tokens_are_refused(api):
    t, base = api
    _, tok = joined(t, "ana")
    assert call(base, "POST", "/c/post", {"thread": "h1", "text": "hi", "author": "op"}, tok)[0] == 200
    assert t.chat.messages("h1")[0]["author"] == "ana"
    assert call(base, "GET", "/c/threads", tok="nope")[0] == 401 and call(base, "GET", "/c/threads")[0] == 401
    t.remove("ana")
    assert call(base, "POST", "/c/post", {"thread": "h1", "text": "again"}, tok)[0] == 401
    assert call(base, "POST", "/c/nothing", {}, t.op_token)[0] == 404
    assert call(base, "POST", "/c/post", {"thread": "../x", "text": "hi"}, t.op_token)[0] == 400


def test_plain_http_is_refused_off_this_machine(api):
    t, base = api
    assert hub.secure("127.0.0.1", {}) and hub.secure("10.0.0.5", {"X-Forwarded-Proto": "https"})
    assert not hub.secure("10.0.0.5", {}) and not hub.secure("10.0.0.5", {"X-Forwarded-Proto": "http"})
    proxied = {"X-Forwarded-For": "203.0.113.9", "X-Forwarded-Proto": "http"}  # a proxy on this machine passing plain http on
    assert call(base, "GET", "/c/threads", tok=t.op_token, headers=proxied)[0] == 403
    assert call(base, "GET", "/c/threads", tok=t.op_token, headers={**proxied, "X-Forwarded-Proto": "https"})[0] == 200
    with pytest.raises(ValueError, match="https"):
        hub.HubClient("http://hub.example.com", "x")
    assert hub.check_url("https://hub.example.com/") == "https://hub.example.com" and hub.check_url("http://localhost:8090")


def test_each_token_has_a_rate_limit(api):
    t, base = api
    codes = [call(base, "GET", "/c/me", tok=t.op_token)[0] for _ in range(45)]
    assert codes[:40] == [200] * 40 and 429 in codes[40:]


def test_a_long_poll_answers_as_soon_as_a_teammate_posts(api):
    t, base = api
    _, tok = joined(t, "ana")
    c = hub.HubClient(base, tok)
    threading.Timer(0.3, lambda: t.post("op", "h1", "here now")).start()
    began = time.monotonic()
    got = c.since(0, wait=2)
    assert [m["text"] for m in got] == ["here now"] and time.monotonic() - began < 1.5
    assert c.since(got[-1]["seq"], wait=0) == []


def test_join_over_the_api_and_the_chat_window_on_a_team(api, tmp_path):
    t, base = api
    login, tok = hub.join(base, t.invite("ana@x.io"), "Ana")
    with pytest.raises(hub.HubError, match="not valid"):
        hub.join(base, "wrong", "Ana")
    b = chatwin.ChatBridge(None, hub.HubClient(base, tok), login)
    assert b.me()["team"] and b.send("h1", "hello team")["ok"]
    assert t.chat.messages("h1")[0]["text"] == "hello team"  # people talk to each other too: not every message is to Kiln
    g = b.create_group("Shop", "acme/shop")["result"]
    assert b.groups()["result"][0]["role"] == "owner" and b.send("t1", "in the group", group=g)["ok"]
    assert t.chat.group_of("t1") == g
    assert not b.invite_repos(g, "nobody")["ok"]
    assert len(b.invite("ben@x.io")["result"]["code"]) > 10  # an owner may invite from the People panel


def test_the_hub_reads_every_message_as_its_platform(t):
    ad = hub.HubAdapter(t.chat)
    t.post("op", "h1", "just talking")
    t.post("op", "h1", "@kiln fix the login")
    ad.post("kiln", "h1", "On it.")
    ms = ad.unhandled()
    assert [(m.platform, m.channel, m.thread, m.user, m.text) for m in ms] == [
        ("kiln", "kiln", "h1", "op", "just talking"), ("kiln", "kiln", "h1", "op", "@kiln fix the login")]  # fmt: skip
    assert ad.unhandled() == []


def test_join_a_team_reads_the_github_login_and_saves_the_token(tmp_path, monkeypatch):
    class P:
        returncode, stdout = 0, "Ana\n"

    ran = []
    api = desktop.Api(tmp_path / "kiln.toml", env={}, execute=lambda argv, **kw: ran.append(argv) or P())
    monkeypatch.setattr(
        hub, "join", lambda url, code, github: ("ana", "tok-secret") if (code, github) == ("C0DE", "Ana") else 1 / 0
    )
    assert api.join_team({"url": "http://127.0.0.1:9", "code": "C0DE"}) == {"ok": True, "login": "ana"}
    assert ran == [["gh", "api", "user", "--jq", ".login"]]
    assert set(signin.saved(api.state_dir)) == {hub.TOKEN_ENV, hub.URL_ENV, hub.LOGIN_ENV}
    assert os.name == "nt" or oct((api.state_dir / signin.FILE).stat().st_mode & 0o777) == "0o600"  # Windows has no POSIX modes
    chat, who = api.local_chat()
    assert isinstance(chat, hub.HubClient) and who == "ana"
    with pytest.raises(ValueError, match="https"):
        api.join_team({"url": "http://hub.example.com", "code": "C0DE"})


def test_solo_this_computer_is_unchanged(tmp_path):
    chat = local.store(tmp_path)
    b = chatwin.ChatBridge(None, chat, "me@x.io")
    assert b.send("1", "fix it")["ok"] and chat.messages("1")[0]["text"] == "@kiln fix it" and not b.me()["team"]
