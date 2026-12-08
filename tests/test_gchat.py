"""Google Chat: the request is proven to come from Google (a real RS256 check against a throw-away key), events become messages, posts
land in the right thread, and the HTTP endpoint answers fast and refuses what it cannot verify."""

import base64
import hashlib
import json
import threading
import urllib.error
import urllib.request

import pytest

from softwarefactory import gchat, inbound
from softwarefactory.chat import Platform
from softwarefactory.gchat import AuthError, GChatAdapter, Jwks, parse_event, verify_jwt

P = 93701133909962698993439296777424832149198772354257376224376652534059727575521
Q = 98417093284000135405537678721322792232847902554227124756214613709104973432257
N, E = P * Q, 65537
D = pow(E, -1, (P - 1) * (Q - 1))
SIZE = (N.bit_length() + 7) // 8
AUD, NOW = "123456", 1_000_000.0


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


JWKS = {"keys": [{"kid": "k1", "n": b64(N.to_bytes(SIZE, "big")), "e": b64(E.to_bytes(3, "big"))}]}


def token(claims=None, kid="k1", alg="RS256", tamper=False):
    c = {"iss": gchat.CHAT_ISSUER, "aud": AUD, "exp": NOW + 600, **(claims or {})}
    h, p = b64(json.dumps({"alg": alg, "kid": kid}).encode()), b64(json.dumps(c).encode())
    digest = hashlib.sha256(f"{h}.{p}".encode()).digest()
    em = b"\x00\x01" + b"\xff" * (SIZE - 3 - len(gchat._SHA256) - 32) + b"\x00" + gchat._SHA256 + digest
    sig = b64(pow(int.from_bytes(em, "big"), D, N).to_bytes(SIZE, "big"))
    if tamper:
        p = b64(json.dumps({**c, "aud": "evil"}).encode())
    return f"{h}.{p}.{sig}"


def ok(t, **kw):
    return verify_jwt(t, JWKS, audience=kw.pop("audience", AUD), now=lambda: NOW, **kw)


def test_a_genuine_token_passes_and_every_forgery_fails():
    assert ok(token())["iss"] == gchat.CHAT_ISSUER
    for bad in (
        token(tamper=True),  # payload changed after signing
        token({"aud": "other"}),
        token({"iss": "accounts.google.com"}),
        token({"exp": NOW - 1}),
        token(kid="unknown"),
        token(alg="HS256"),
        "not.a.jwt",
        "garbage",
    ):
        with pytest.raises(AuthError):
            ok(bad)
    with pytest.raises(AuthError):
        ok(token(), audience="999")
    with pytest.raises(AuthError):
        ok(token({"email": "x@evil"}), email="bot@proj.iam.gserviceaccount.com")
    assert ok(token({"email": "bot@proj.iam.gserviceaccount.com"}), email="bot@proj.iam.gserviceaccount.com")


def test_a_rejection_names_the_setting_to_fix(capsys):
    with pytest.raises(AuthError, match="got iss=.* aud='https://h/chat', want .* and '%s'" % AUD):
        ok(token({"aud": "https://h/chat"}))  # the Chat app's authentication audience is set to the URL, not the project number
    with pytest.raises(AuthError, match="add-on"):
        ok(token(kid="addon"))
    status, _, _ = gchat.make_http(lambda h: ok(token(kid="addon")))({}, b"{}")
    assert status == 401 and "gchat: rejected a request: not signed by a Google Chat key" in capsys.readouterr().err


def test_keys_are_cached_and_refetched_once_when_a_key_id_is_unknown():
    fetched = []
    j = Jwks(fetch=lambda url: fetched.append(url) or JWKS, clock=lambda: NOW)
    verify = j.verifier(audience=AUD, now=lambda: NOW)
    verify("Bearer " + token())
    verify("Bearer " + token())
    assert len(fetched) == 1
    with pytest.raises(AuthError):
        verify("Bearer " + token(kid="rotated"))
    assert len(fetched) == 2  # one refetch, then the answer stands
    with pytest.raises(AuthError):
        verify("no bearer")


def test_if_googles_keys_cannot_be_fetched_the_request_is_refused():
    def down(url):
        raise OSError("no network")

    with pytest.raises(AuthError, match="could not get"):
        Jwks(fetch=down, clock=lambda: NOW).verifier(audience=AUD)("Bearer " + token())


def event(
    text="@factory build x", arg=" build x", user="ruchir@example.com", thread="spaces/S1/threads/T1", kind="HUMAN", reply=True
):
    return {
        "type": "MESSAGE",
        "space": {"name": "spaces/S1"},
        "message": {
            "text": text,
            "argumentText": arg,
            "sender": {"name": "users/1", "email": user, "type": kind},
            "thread": {"name": thread},
            "threadReply": reply,
        },
    }


def test_events_become_messages_in_both_shapes_and_other_events_are_ignored():
    m = parse_event(event())
    assert (m.platform, m.channel, m.thread, m.user, m.text, m.user_is_bot) == (
        "gchat",
        "S1",
        "T1",
        "ruchir@example.com",
        "@factory build x",
        False,
    )
    addon = {"chat": {"messagePayload": {"space": {"name": "spaces/S1"}, "message": event()["message"]}}}
    assert parse_event(addon) == m
    assert parse_event(event(kind="BOT")).user_is_bot
    assert parse_event({"type": "ADDED_TO_SPACE", "space": {"name": "spaces/S1"}}) is None
    assert parse_event(event(arg="  ")).text == "@factory"  # a bare mention
    assert parse_event(event(reply=False)).thread == gchat.MAIN  # every top-level message: one conversation in the chat itself
    plain = event()
    del plain["message"]["argumentText"]
    assert parse_event(plain).text == "@factory build x"


def test_posts_go_into_the_same_thread_and_history_keeps_both_sides(tmp_path):
    sent = []
    a = GChatAdapter({"S1": "https://chat.example/hook?key=k&token=t"}, tmp_path, post=lambda url, body: sent.append((url, body)))
    a.record(parse_event(event()))
    a.post("S1", "T1", "hello")
    url, body = sent[0]
    assert url.endswith("&messageReplyOption=REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD") and body["thread"] == {
        "name": "spaces/S1/threads/T1"
    }
    assert [(m.user, m.text) for m in a.history("S1", "T1")] == [("ruchir@example.com", "@factory build x"), ("factory", "hello")]
    assert a.history("S1", "other") == []
    a.post("S1", "T1", "x" * 9000)
    assert len(sent[1][1]["text"]) < 4096
    with pytest.raises(KeyError):
        a.post("S2", "T1", "no webhook for this space")
    a.post("S1", gchat.MAIN, "in the chat itself")
    assert sent[-1] == ("https://chat.example/hook?key=k&token=t", {"text": "in the chat itself"})  # top-level, no new thread


def test_the_endpoint_answers_fast_refuses_what_it_cannot_verify_and_hands_messages_to_the_worker(tmp_path):
    seen, done = [], threading.Event()

    def verify(header):
        if header != "Bearer good":
            raise AuthError("no")

    def handle(m):
        seen.append(m)
        done.set()

    adapter = GChatAdapter({}, tmp_path)
    server = inbound.serve(Platform("gchat", "/chat", adapter, gchat.make_http(verify), lambda x: ""), handle, port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def post(path, body, auth="Bearer good"):
        req = urllib.request.Request(base + path, json.dumps(body).encode(), {"Authorization": auth})
        try:
            return urllib.request.urlopen(req, timeout=5).status
        except urllib.error.HTTPError as e:
            return e.code

    try:
        assert post("/chat", event(), auth="Bearer forged") == 401 and not seen
        assert post("/other", event()) == 404
        assert post("/chat", event()) == 200
        assert done.wait(5) and seen[0].text == "@factory build x"
        assert post("/chat", {"type": "REMOVED_FROM_SPACE"}) == 200
    finally:
        server.shutdown()
        server.pool.shutdown()


def test_a_thread_the_factory_made_up_goes_by_thread_key_because_chat_rejects_it_as_a_name(tmp_path):
    sent = []
    a = GChatAdapter({"S1": "https://chat.example/hook?key=k"}, tmp_path, post=lambda url, body: sent.append((url, body)))
    a.post("S1", "sched-incident", "3 500s on /orders")
    assert sent[0][1]["thread"] == {"threadKey": "sched-incident"} and "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD" in sent[0][0]
