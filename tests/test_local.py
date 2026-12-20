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
        "me", "projects", "attach", "threads", "messages", "since", "send", "open_url", "notify", "settings", "update", "update_check",
        "update_job", "relaunch",
        # a team's groups and people (hub.py); solo they only say so
        "groups", "people", "sections", "save_sections", "create_group", "add_member", "remove_member", "repo_access", "invite_repos",
        "invite",
    }  # fmt: skip
    assert not b.groups()["ok"] and not b.invite_repos("g", "x")["ok"]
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
        self.kw, self.shown, self.hidden, self.destroyed = kw, 0, 0, 0
        self.events = type("E", (), {"closed": Hook(), "closing": Hook()})()

    def show(self):
        self.shown += 1

    def hide(self):
        self.hidden += 1

    def destroy(self):
        self.destroyed += 1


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


def test_once_set_up_the_chat_is_the_app_and_setup_is_settings(tmp_path, monkeypatch):
    a = api(tmp_path)
    assert a.save({"answers": ANS(tmp_path, platform="local", chat={"port": "8080"})})["ok"]
    made = []
    wv = type("W", (), {"create_window": staticmethod(lambda title, **kw: made.append(FakeWin(title=title, **kw)) or made[-1])})
    b = desktop.Bridge(a)
    b._window = setup = FakeWin()
    monkeypatch.setattr(b, "_open_chat", lambda: desktop.Bridge._open_chat(b, wv))  # a fake web view
    assert b.start()["ok"] and len(made) == 1 and setup.hidden == 1  # Start opens the chat and puts setup away
    assert b._closing_settings() is False and setup.hidden == 2  # closing setup only hides it while the chat is open
    assert b.settings() == {"ok": True} and setup.shown == 1  # Settings in the chat brings it back
    made[0].events.closed[0]()  # closing the chat quits Kiln
    assert b._chat is None and setup.destroyed == 1 and b._closing_settings() is True


def test_claude_codes_steps_stream_into_the_chat_as_they_happen(tmp_path):
    from kiln.sandbox import runner

    assert "stream-json" in runner.claude_command("hi", ["Read"], 1.0, stream=True)
    assert runner.describe({"name": "Read", "input": {"file_path": "/workspace/app/orders.py"}}) == "Reading app/orders.py"
    assert runner.describe({"name": "Bash", "input": {"command": "pytest -q"}}) == "Running pytest -q"
    events = [
        '{"type":"system","subtype":"init"}',
        '{"type":"assistant","message":{"content":[{"type":"text","text":"Let me look."},'
        '{"type":"tool_use","name":"Grep","input":{"pattern":"divide"}}]}}',
        "not json",
        '{"type":"result","result":"Found it.","session_id":"s1","total_cost_usd":0.01}',
    ]
    steps = []
    assert runner.stream_events(events, steps.append)["result"] == "Found it." and steps == ["Searching for divide"]
    assert runner.stream_events(events, lambda s: 1 / 0)["session_id"] == "s1"  # a broken progress line never loses the answer

    class Proc:
        def __init__(self, *a, **kw):
            self.stdout, self.stderr, self.returncode = iter(events), type("E", (), {"read": lambda self: ""})(), 0

        def wait(self):
            return 0

        def kill(self):
            pass

    r = runner.SandboxRunner("chat", popen=Proc)
    done = r._stream(["docker", "run"], 30, steps.append)
    assert done.returncode == 0 and runner.parse_result(done) == "Found it."
    chat = local.store(tmp_path)
    ad = local.LocalAdapter(chat)
    ad.step("local", "1", "Reading app/orders.py")
    ad.post("local", "1", "Done.")
    assert [m["kind"] for m in chat.messages("1")] == ["step", "text"] and [m.text for m in ad.history("local", "1")] == ["Done."]


def test_threads_are_filed_under_projects_and_files_are_attached_to_them(tmp_path):
    chat = local.store(tmp_path / "s")
    b = chatwin.ChatBridge(None, chat, "me@x.io", projects=[{"name": "api", "description": "the API"}])
    pick = tmp_path / "trace.log"
    pick.write_text("boom")
    assert b.attach("t1", [str(pick), str(tmp_path / "missing")]) == {"ok": True, "files": [{"name": "trace.log", "size": 4}]}
    assert b.send("t1", "why does this fail?", "api", ["trace.log"]) == {"ok": True}
    assert b.send("t2", "elsewhere", "not-a-repo") == {"ok": True}
    assert [(t["id"], t["project"]) for t in chat.threads()] == [("t2", ""), ("t1", "api")]
    assert chat.messages("t1")[0]["text"] == "@kiln why does this fail?\n\nAttached (in /uploads): trace.log"
    ad = local.LocalAdapter(chat)
    assert ad.project("t1") == "api" and ad.uploads("t1") == tmp_path / "s" / "uploads" / "t1" and ad.uploads("t2") is None
    assert local.safe_name("../../etc/passwd") == "passwd" and local.safe_name(".env") == "env"
    assert b.attach("../x", [str(pick)])["ok"] is False


def test_an_older_chat_db_gains_the_project_and_group_columns(tmp_path):
    import sqlite3

    (tmp_path / "s").mkdir()
    con = sqlite3.connect(tmp_path / "s" / "chat.db")
    con.execute("CREATE TABLE chat_threads (id TEXT PRIMARY KEY, title TEXT, created REAL, last REAL)")
    con.execute("INSERT INTO chat_threads VALUES ('old', 'hi', 1, 1)")
    con.commit()
    con.close()
    chat = local.store(tmp_path / "s")
    assert chat.threads()[0] == {"id": "old", "title": "hi", "last": 1.0, "project": "", "group": ""}


def test_the_sandbox_mounts_a_threads_attachments_read_only(tmp_path):
    from kiln.sandbox import containers, runner

    done = type("P", (), {"returncode": 0, "stdout": "", "stderr": ""})()
    eng = containers.get_engine("docker", which=lambda n: "/bin/docker", execute=lambda *a, **k: done)
    argv = runner.run_argv(eng, "box", "net", "chat", tmp_path, "10.0.0.2", None, ["claude"], uploads=tmp_path / "up")
    assert f"{tmp_path / 'up'}:/uploads:ro" in " ".join(argv)


def test_a_thread_with_no_project_is_filed_under_the_repo_kiln_works_in(tmp_path):
    chat = local.store(tmp_path)
    chat.post("old", "me@x.io", "hi")  # from before projects: no project
    chat.post("new", "me@x.io", "hi", project="portfolio")
    adapter = local.LocalAdapter(chat)
    adapter.refile(lambda th: {"old": "grok-bot", "new": "other"}.get(th, ""))
    assert {t["id"]: t["project"] for t in chat.threads()} == {"old": "grok-bot", "new": "portfolio"}  # a filed thread stays put
