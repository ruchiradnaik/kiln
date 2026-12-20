"""The local chat page: no chat app, only this machine, every message addressed to Kiln."""

import json
import threading
import urllib.error
import urllib.request
from dataclasses import replace

import pytest
from test_desktop import ANS, api

from kiln import config, desktop, inbound, local, platforms
from kiln.chat import Message

H = {"host": "127.0.0.1:8080", "content-type": "application/json"}


def cfg_for(tmp_path, table=""):
    f = tmp_path / "f.toml"
    f.write_text(f'repo = "."\nstate_dir = "{tmp_path.as_posix()}/s"\ntriggerers = ["me@x.io"]\nchat_platform = "local"\n{table}')
    return config.load(f)


def test_only_this_machine_may_chat(tmp_path):
    http = local.make_http(local.LocalAdapter(tmp_path), "me@x.io")
    body = json.dumps({"thread": "1", "text": "hi"}).encode()
    assert http({**H, "host": "evil.test:8080"}, body)[0] == 403  # DNS rebinding
    assert http({**H, "origin": "https://evil.test"}, body)[0] == 403  # another site's page
    assert http({**H, "content-type": "text/plain"}, body)[0] == 403  # a cross-site form or no-cors fetch
    assert http(H, json.dumps({"thread": "../x", "text": "hi"}).encode())[0] == 400
    assert http({**H, "host": "localhost:8080", "origin": "http://localhost:8080"}, body)[0] == 200
    with pytest.raises(config.ConfigError, match="127.0.0.1"):
        platforms.build(cfg_for(tmp_path, "[local]\nhost = '0.0.0.0'\n"), {})


def test_a_message_is_addressed_to_kiln_as_the_person_and_reads_back(tmp_path):
    ad = local.LocalAdapter(tmp_path)
    http = local.make_http(ad, "me@x.io")
    status, _, m = http(H, json.dumps({"thread": "7", "text": "fix the 500"}).encode())
    assert status == 200 and m == Message("local", "local", "7", "me@x.io", "@kiln fix the 500", False)
    assert http(H, json.dumps({"thread": "7", "text": "@kiln build x"}).encode())[2].text == "@kiln build x"
    ad.record(m)
    ad.post("local", "7", "On it.")
    status, body, m = http(H, json.dumps({"thread": "7"}).encode())
    out = json.loads(body)
    assert m is None and [r["text"] for r in out["messages"]] == ["@kiln fix the 500", "On it."]
    assert out["threads"] == [{"id": "7", "title": "fix the 500"}]


def test_kiln_serve_shows_the_page_and_hands_messages_on(tmp_path):
    p = platforms.build(replace(cfg_for(tmp_path), chat={"port": 0}), {})
    assert (p.name, p.path, p.ops("retro")) == ("local", "/local", "local/sched-retro")
    seen, done = [], threading.Event()
    server = inbound.serve(p, lambda m: (seen.append(m), done.set()), port=0)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/local"
    try:
        with urllib.request.urlopen(url) as r:  # noqa: S310 - local test server
            assert r.headers["Content-Type"].startswith("text/html") and b"Kiln" in r.read()
        req = urllib.request.Request(
            url, json.dumps({"thread": "1", "text": "hi"}).encode(), {"Content-Type": "application/json"}
        )
        assert urllib.request.urlopen(req).status == 200  # noqa: S310
        assert done.wait(5) and seen[0].user == "me@x.io" and seen[0].text == "@kiln hi"
    finally:
        server.shutdown()


def test_setup_needs_no_public_url_for_the_local_page(tmp_path):
    a = api(tmp_path)
    assert a.save({"answers": ANS(tmp_path, platform="local", chat={"port": "8080"})})["ok"]
    cfg = config.load(tmp_path / "kiln.toml")
    assert cfg.chat_platform == "local" and platforms.build(cfg, {}).path == "/local"
    assert a.current()["platform"] == "local" and desktop.Bridge(a).platforms()["local"]["fields"] == []
