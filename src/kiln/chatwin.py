"""The Kiln app's chat window (PLAN_TEAM_CHAT.md C0): what its page may call. The page shows text agents wrote, so it gets the chat and the
update and nothing of the setup window (no sign-ins, no saving settings). Messages go to the chat tables (local.py); `kiln serve` answers.

Desktop notifications: macOS through osascript, Linux through notify-send, the text passed as arguments, never as script.
shortcut: no notification on Windows yet (a toast needs an app id or a helper); add one when a Windows user asks."""

from __future__ import annotations

import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

from . import __version__, local


def notify(title: str, body: str, run=subprocess.Popen, which=shutil.which, platform: str = sys.platform) -> bool:
    title, body = title[:80], body[:240]
    if platform == "darwin":
        script = ["-e", "on run argv", "-e", "display notification (item 2 of argv) with title (item 1 of argv)", "-e", "end run"]
        run(["osascript", *script, title, body])
        return True
    if platform.startswith("linux") and which("notify-send"):
        run(["notify-send", "--", title, body])
        return True
    return False


MAX_FILE = 25 * 1024 * 1024  # bytes, per attached file
MAX_FILES = 10  # per message


class ChatBridge:
    def __init__(self, bridge, chat, person: str, notify=notify, open_url=webbrowser.open, projects=()):
        self._bridge, self._chat, self._person, self._notify, self._open = bridge, chat, person, notify, open_url
        self._projects = list(projects)  # [{"name", "description"}]: the repos in kiln.toml, one project each

    def me(self) -> dict:
        return {"login": self._person, "version": __version__, "files": hasattr(self._chat, "state_dir")}

    def projects(self) -> list[dict]:
        return self._projects

    def attach(self, thread: str, paths: list) -> dict:
        """Copy files the person picked into the thread's attachments folder (mounted read-only at /uploads for Claude Code)."""
        if not local.THREAD.match(str(thread)) or not hasattr(self._chat, "state_dir"):
            return {"ok": False, "error": "Nothing to attach to."}
        folder = self._chat.state_dir / "uploads" / str(thread)
        got = []
        for p in [Path(str(x)) for x in list(paths)[:MAX_FILES]]:
            if not p.is_file():
                continue
            if p.stat().st_size > MAX_FILE:
                return {"ok": False, "error": f"{p.name} is over {MAX_FILE // 1024 // 1024} MB."}
            folder.mkdir(parents=True, exist_ok=True)
            name = local.safe_name(p.name)
            shutil.copyfile(p, folder / name)
            got.append({"name": name, "size": p.stat().st_size})
        return {"ok": True, "files": got}

    def threads(self) -> list[dict]:
        return self._chat.threads()

    def messages(self, thread: str, after: int = 0) -> list[dict]:
        return self._chat.messages(thread, int(after)) if local.THREAD.match(str(thread)) else []

    def since(self, after: int = 0) -> list[dict]:
        return self._chat.since(int(after))

    def send(self, thread: str, text: str, project: str = "", files: list | None = None) -> dict:
        """`project`: the repo a new thread is filed under. `files`: names already attached with `attach`; the message says where
        Claude Code finds them."""
        names = [local.safe_name(str(f)) for f in (files or [])][:MAX_FILES]
        text = str(text).strip()
        if not local.THREAD.match(str(thread)) or not (text or names):
            return {"ok": False, "error": "Nothing to send."}
        if names:
            text = f"{text}\n\nAttached (in /uploads): {', '.join(names)}".strip()
        known = {p["name"] for p in self._projects}
        self._chat.post(thread, self._person, local.addressed(text), project=project if project in known else "")
        return {"ok": True}

    def open_url(self, url: str) -> dict:
        if not str(url).startswith("https://"):
            return {"ok": False, "error": "Only https links open."}
        self._open(str(url))
        return {"ok": True}

    def notify(self, title: str, body: str) -> dict:
        return {"ok": self._notify(str(title), str(body))}

    def settings(self) -> dict:
        return self._bridge.settings()

    def update_check(self) -> dict:
        """Asks GitHub now (the page does when it opens and every 30 minutes), so a release shows without waiting for `kiln serve`."""
        return self._bridge.update_check()

    def update(self) -> dict:
        return self._bridge.update()

    def update_job(self) -> dict:
        j = self._bridge._api.jobs.get("update")
        return {"running": j.running, "code": j.code} if j else {}

    def relaunch(self) -> dict:
        return self._bridge.relaunch()
