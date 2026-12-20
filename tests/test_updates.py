"""Updates: the release check, `kiln update`, the setup window's Update button and the once-per-person notice in chat."""

import json

from test_desktop import FakeJob, api

from kiln import __version__, desktop, updates, wiring
from kiln.chat import Message

NEXT = "v99.0.0"


def release(tag=NEXT):
    return lambda url: {"tag_name": tag}


def offline(url):
    raise OSError("no network")


def test_the_latest_release_is_a_version_tag_or_nothing():
    assert updates.latest(release()) == NEXT
    assert updates.latest(release("nightly")) == "" and updates.latest(offline) == ""
    assert updates.newer(NEXT) and not updates.newer(f"v{__version__}") and not updates.newer("")
    assert updates.newer("v1.10.0", "1.9.9") and not updates.newer("v1.1.0", "1.1.0")


def test_only_an_installer_install_updates_itself():
    assert updates.from_installer("/Users/x/.local/share/uv/tools/kiln")
    assert not updates.from_installer("/Users/x/code/kiln/.venv")
    assert "source checkout" in updates.why_not(NEXT, "/bin/uv", prefix="/x/.venv")
    assert "uv is not" in updates.why_not(NEXT, "", prefix="/x/tools/kiln")
    assert "latest release" in updates.why_not(f"v{__version__}", "/bin/uv", prefix="/x/tools/kiln")
    assert updates.why_not(NEXT, "/bin/uv", prefix="/x/tools/kiln") == ""


def test_kiln_update_runs_the_installers_command(monkeypatch, tmp_path):
    uv = tmp_path / "uv"
    uv.write_text("")
    monkeypatch.setattr(updates, "from_installer", lambda prefix: True)
    monkeypatch.setattr(updates, "WINDOWS", False)
    calls, out = [], []
    rc = updates.run(out.append, release(), lambda n: str(uv), lambda argv: calls.append(argv) or 0)
    assert rc == 0 and calls == [
        [str(uv), "tool", "install", "--force", "--python", "3.13", f"git+https://github.com/{updates.REPO}@{NEXT}"]
    ]
    assert "Updated to v99.0.0" in out[-1]
    assert updates.run(out.append, release(), lambda n: str(uv), lambda argv: 1) == 1 and "unchanged" in out[-1]
    assert updates.run(out.append, offline, lambda n: str(uv), lambda argv: 0) == 1 and "Could not ask" in out[-1]


def test_on_windows_the_install_waits_for_kiln_to_exit():
    seen = []
    updates.after_exit(["uv", "tool", "install"], ["C:\\kiln\\kiln-app.exe"], spawn=lambda argv, **kw: seen.append(argv))
    assert seen[0][:2] == ["cmd", "/c"]
    assert seen[0][2] == 'timeout /t 3 /nobreak >nul & uv tool install && start "" C:\\kiln\\kiln-app.exe'


def test_each_person_hears_of_a_release_once_and_github_is_asked_once_a_day(tmp_path):
    asked, clock = [], [1000.0]

    def fetch(url):
        asked.append(url)
        return {"tag_name": NEXT}

    n = updates.Notice(tmp_path / "update.json", fetch, lambda: clock[0])
    assert NEXT in n.for_person("a@x.io") and "kiln update" in n.for_person("b@x.io")
    assert n.for_person("a@x.io") == "" and len(asked) == 1
    again = updates.Notice(tmp_path / "update.json", fetch, lambda: clock[0])  # after a restart it remembers who was told
    assert again.for_person("b@x.io") == ""
    clock[0] += updates.DAY
    assert again.for_person("c@x.io") and len(asked) == 2
    quiet = updates.Notice(tmp_path / "q.json", release(f"v{__version__}"), lambda: 0.0)
    assert quiet.for_person("a@x.io") == "" and json.loads((tmp_path / "q.json").read_text())["latest"] == f"v{__version__}"


def test_the_setup_window_offers_the_update_and_runs_it_as_a_job(monkeypatch, tmp_path):
    a = api(tmp_path)
    monkeypatch.setattr(updates, "latest", lambda fetch=None: NEXT)
    monkeypatch.setattr(updates, "uv", lambda which=None: "/bin/uv")
    monkeypatch.setattr(updates, "WINDOWS", False)
    assert a.update_check() == {"current": __version__, "latest": NEXT, "newer": True, "notes": updates.notes_url(NEXT)}
    monkeypatch.setattr(updates, "from_installer", lambda prefix=None: False)
    assert "source checkout" in a.update()["error"]
    monkeypatch.setattr(updates, "from_installer", lambda prefix=None: True)
    assert a.update() == {"ok": True}
    assert isinstance(a.jobs["update"], FakeJob) and a.jobs["update"].argv[-1].endswith(f"@{NEXT}")
    assert set(desktop.Bridge(a).update_check()) == {"current", "latest", "newer", "notes"}


def test_kiln_serve_says_a_release_in_chat_unasked_where_it_can(tmp_path):
    posts = []
    ad = type("A", (), {"post": lambda self, c, t, x: posts.append((c, t, x))})()
    n = updates.Notice(tmp_path / "u.json", release(), lambda: 0.0)
    here = type("P", (), {"adapter": ad, "ops": lambda self, name: f"local/sched-{name}"})()
    wiring.update_notice(here, n)
    wiring.update_notice(here, n)
    wiring.update_notice(here, n, Message("local", "local", "1", "me@x.io", "@kiln hi"))  # the ops thread already said it
    assert [p[:2] for p in posts] == [("local", "sched-update")] and NEXT in posts[0][2]
    posts.clear()
    n = updates.Notice(tmp_path / "v.json", release(), lambda: 0.0)
    none = type("P", (), {"adapter": ad, "ops": lambda self, name: ""})()
    wiring.update_notice(none, n)  # no ops thread: wait for a person
    wiring.update_notice(none, n, Message("slack", "C1", "1.2", "a@x.io", "talking among ourselves"))
    wiring.update_notice(none, n, Message("slack", "C1", "1.2", "a@x.io", "@kiln fix it"))
    wiring.update_notice(none, n, Message("slack", "C1", "1.3", "a@x.io", "@kiln and this"))
    assert [p[:2] for p in posts] == [("C1", "1.2")]
