"""This computer: the Kiln app is the chat. Its messages and Kiln's replies meet in the chat tables; nothing listens on a port."""

import pytest
from test_desktop import ANS, api

from kiln import chatwin, config, desktop, local, platforms, wiring


def cfg_for(tmp_path, table=""):
    f = tmp_path / "f.toml"
    f.write_text(f'repo = "."\nstate_dir = "{tmp_path.as_posix()}/s"\ntriggerers = ["me@x.io"]\nchat_platform = "local"\n{table}')
    return config.load(f)


def test_the_chat_tables_keep_threads_in_order(tmp_path):
    clock = [1.0]
    chat = local.store(tmp_path, lambda: clock[0])
    chat.post("7", "me@x.io", "@kiln fix the 500")
    clock[0] = 2.0
    chat.post("8", "me@x.io", "@kiln another")
    chat.post("7", "kiln", "On it.")
    assert [t["id"] for t in chat.threads()] == ["7", "8"] and chat.threads()[0]["title"] == "@kiln fix the 500"
    assert [m["text"] for m in chat.messages("7")] == ["@kiln fix the 500", "On it."]
    assert [m["seq"] for m in chat.since(1)] == [2, 3] and chat.messages("7", after=1)[0]["author"] == "kiln"


def test_kiln_serve_hands_each_message_on_once_and_answers_in_its_thread(tmp_path):
    cfg = cfg_for(tmp_path)
    p = platforms.build(cfg, {})
    assert (p.name, p.http, p.ops("update")) == ("local", None, "local/sched-update")
    app = local.store(cfg.state_dir)  # what the Kiln app writes
    app.post("1", "me@x.io", local.addressed("fix it"))
    seen = []

    class Pool:
        def submit(self, fn, *a):
            fn(*a)

    def handle(m):
        seen.append(m)
        p.adapter.post(m.channel, m.thread, "Done: https://github.com/o/r/pull/12")

    assert wiring.poll_local(p.adapter, Pool(), handle) == 1
    assert seen[0].user == "me@x.io" and seen[0].text == "@kiln fix it" and not seen[0].user_is_bot
    again = platforms.build(cfg, {})  # a restart answers nothing twice, and never its own replies
    assert wiring.poll_local(again.adapter, Pool(), handle) == 0
    assert [(m.user, m.user_is_bot) for m in again.adapter.history("local", "1")] == [("me@x.io", False), ("factory", True)]
    p.adapter.post("local", "sched-update", "Kiln v9.0.0 is out (this is 1.2.0).")
    assert app.messages("sched-update")[0]["kind"] == "notice"


def test_somebody_must_be_named_to_chat_here(tmp_path):
    f = tmp_path / "f.toml"
    f.write_text(f'repo = "."\nstate_dir = "{tmp_path.as_posix()}/s"\nchat_platform = "local"\n')
    with pytest.raises(config.ConfigError, match="triggerers"):
        platforms.build(config.load(f), {})
    assert local.person(cfg_for(tmp_path, "[local]\nuser = 'other@x.io'\n")) == "other@x.io"


def test_the_chat_window_can_chat_and_update_and_nothing_else(tmp_path):
    chat, opened, notes = local.store(tmp_path), [], []
    b = chatwin.ChatBridge(None, chat, "me@x.io", notify=lambda t, x: notes.append((t, x)) or True, open_url=opened.append)
    assert {m for m in dir(b) if not m.startswith("_")} == {
        "me", "threads", "messages", "since", "send", "open_url", "notify", "update", "update_job", "relaunch",
    }  # fmt: skip
    assert b.send("1", "fix it") == {"ok": True} and chat.messages("1")[0] | {"at": 0} == {
        "seq": 1, "thread": "1", "author": "me@x.io", "kind": "text", "text": "@kiln fix it", "at": 0,
    }  # fmt: skip
    assert not b.send("../x", "hi")["ok"] and not b.send("1", "  ")["ok"] and b.messages("../x") == []
    assert not b.open_url("file:///etc/passwd")["ok"] and b.open_url("https://github.com/o/r/pull/1")["ok"]
    assert opened == ["https://github.com/o/r/pull/1"] and b.notify("Kiln", "Go?") == {"ok": True}
    assert b.me()["login"] == "me@x.io"


def test_desktop_notifications_pass_the_text_as_arguments():
    runs = []
    assert chatwin.notify("Kiln", 'say "hi"; rm -rf ~', runs.append, lambda n: None, "darwin")
    assert runs[0][0] == "osascript" and runs[0][-2:] == ["Kiln", 'say "hi"; rm -rf ~']
    assert chatwin.notify("Kiln", "x", runs.append, lambda n: "/usr/bin/notify-send", "linux") and runs[1] == [
        "notify-send",
        "--",
        "Kiln",
        "x",
    ]
    assert not chatwin.notify("Kiln", "x", runs.append, lambda n: None, "win32")


class FakeWin:
    def __init__(self, **kw):
        self.kw, self.shown, self.events = kw, 0, type("E", (), {"closed": Hook()})()

    def show(self):
        self.shown += 1


class Hook(list):
    def __iadd__(self, fn):
        self.append(fn)
        return self


def test_the_kiln_app_opens_the_chat_in_a_window_of_its_own(tmp_path):
    a = api(tmp_path)
    assert a.local_chat() is None and "chat app" in desktop.Bridge(a).open_chat()["error"]
    assert a.save({"answers": ANS(tmp_path, platform="local", chat={"port": "8080"})})["ok"]
    chat, who = a.local_chat()
    assert who == "a@x.io"
    made = []
    wv = type("W", (), {"create_window": staticmethod(lambda title, **kw: made.append(FakeWin(title=title, **kw)) or made[-1])})
    b = desktop.Bridge(a)
    b._open_chat(wv)
    b._open_chat(wv)  # a second call brings the same window to the front
    assert len(made) == 1 and made[0].shown == 1 and "url" not in made[0].kw
    assert "Ask Kiln" in made[0].kw["html"] and "data:font/woff2;base64," in made[0].kw["html"]
    assert isinstance(made[0].kw["js_api"], chatwin.ChatBridge)
    made[0].events.closed[0]()
    assert b._chat is None
    assert "http://127.0.0.1" not in made[0].kw["html"] and "https://fonts" not in made[0].kw["html"]
