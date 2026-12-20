"""The Kiln app's chat window (PLAN_TEAM_CHAT.md C0): what its page may call. The page shows text agents wrote, so it gets the chat and the
update and nothing of the setup window (no sign-ins, no saving settings). Messages go to the chat tables (local.py); `kiln serve` answers.

Desktop notifications: macOS through osascript, Linux through notify-send, the text passed as arguments, never as script.
shortcut: no notification on Windows yet (a toast needs an app id or a helper); add one when a Windows user asks."""

from __future__ import annotations

import shutil
import subprocess
import sys
import webbrowser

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


class ChatBridge:
    def __init__(self, bridge, chat, person: str, notify=notify, open_url=webbrowser.open):
        self._bridge, self._chat, self._person, self._notify, self._open = bridge, chat, person, notify, open_url

    def me(self) -> dict:
        return {"login": self._person, "version": __version__}

    def threads(self) -> list[dict]:
        return self._chat.threads()

    def messages(self, thread: str, after: int = 0) -> list[dict]:
        return self._chat.messages(thread, int(after)) if local.THREAD.match(str(thread)) else []

    def since(self, after: int = 0) -> list[dict]:
        return self._chat.since(int(after))

    def send(self, thread: str, text: str) -> dict:
        if not local.THREAD.match(str(thread)) or not str(text).strip():
            return {"ok": False, "error": "Nothing to send."}
        self._chat.post(thread, self._person, local.addressed(str(text)))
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

    def update(self) -> dict:
        return self._bridge.update()

    def update_job(self) -> dict:
        j = self._bridge._api.jobs.get("update")
        return {"running": j.running, "code": j.code} if j else {}

    def relaunch(self) -> dict:
        return self._bridge.relaunch()
