"""The desktop app's engine: one JSON line in, one out, and window effects for the shell."""

import io
import json

from test_desktop import ANS, api

from kiln import appbridge


def bridge_for(tmp_path, local=True):
    a = api(tmp_path)
    if local:
        assert a.save({"answers": ANS(tmp_path, platform="local", chat={"port": "8080"})})["ok"]
    out = io.StringIO()
    b = appbridge.AppBridge(str(a.cfg_path), out)
    b.api.spawn, b.api.which, b.api.execute, b.api.env = a.spawn, a.which, a.execute, a.env  # the fakes from test_desktop
    return b, out


def lines(out):
    return [json.loads(x) for x in out.getvalue().splitlines()]


def test_set_up_with_this_computer_the_app_starts_kiln_and_opens_the_chat(tmp_path):
    b, out = bridge_for(tmp_path)
    b.handle(json.dumps({"id": 1, "window": "app", "method": "boot", "args": []}))
    got = lines(out)
    assert {"effect": "open", "window": "chat"} in got and {"effect": "hide", "window": "settings"} in got
    assert {"id": 1, "result": {"chat_first": True}} in got and b.api.jobs["factory"].argv[-1] == "serve"


def test_calls_reach_the_same_bridges_the_pages_use(tmp_path):
    b, out = bridge_for(tmp_path)
    b.handle(json.dumps({"id": 1, "window": "app", "method": "boot"}))
    b.handle(json.dumps({"id": 2, "window": "chat", "method": "send", "args": ["t1", "fix it"]}))
    b.handle(json.dumps({"id": 3, "window": "chat", "method": "messages", "args": ["t1", 0]}))
    b.handle(json.dumps({"id": 4, "window": "settings", "method": "current", "args": []}))
    b.handle(json.dumps({"id": 5, "window": "chat", "method": "settings", "args": []}))
    got = {x["id"]: x for x in lines(out) if "id" in x}
    assert got[2]["result"] == {"ok": True} and got[3]["result"][0]["text"] == "@kiln fix it"
    assert got[4]["result"]["platform"] == "local" and {"effect": "show", "window": "settings"} in lines(out)


def test_nothing_private_is_callable_and_a_bad_line_is_ignored(tmp_path):
    b, out = bridge_for(tmp_path, local=False)
    b.handle("not json")
    b.handle(json.dumps({"id": 1, "window": "settings", "method": "_remember", "args": ["X", "y"]}))
    b.handle(json.dumps({"id": 2, "window": "chat", "method": "send", "args": ["1", "hi"]}))  # no chat window yet
    b.handle(json.dumps({"id": 3, "window": "app", "method": "boot"}))
    got = {x["id"]: x for x in lines(out)}
    assert "no call" in got[1]["error"] and "no call" in got[2]["error"] and got[3]["result"] == {"chat_first": False}


def test_an_update_restarts_the_whole_app_and_quitting_stops_kiln(tmp_path):
    b, out = bridge_for(tmp_path)
    b.handle(json.dumps({"id": 1, "window": "settings", "method": "relaunch"}))
    assert {"effect": "restart", "window": ""} in lines(out)
    stopped = []
    b.api.stop = lambda _=None: stopped.append(1)
    assert b.serve(io.StringIO("")) == 0 and stopped == [1]
