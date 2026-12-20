"""The Kiln app's chat window (PLAN_TEAM_CHAT.md C0, C1): what its page may call. The page shows text agents wrote, so it gets the chat and
the update and nothing of the setup window (no sign-ins, no saving settings). Solo (This computer), messages go to the chat tables
(local.py) and `kiln serve` answers; on a team, to the hub (hub.HubClient, the token stays in Python), with its groups and people.

Desktop notifications: macOS through osascript, Linux through notify-send, the text passed as arguments, never as script.
shortcut: no notification on Windows yet (a toast needs an app id or a helper); add one when a Windows user asks."""

from __future__ import annotations

import shutil
import subprocess
import sys
import webbrowser
from pathlib import Path

from . import __version__, hub, local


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

    @property
    def _team(self) -> bool:
        return isinstance(self._chat, hub.HubClient)

    def me(self) -> dict:
        return {"login": self._person, "version": __version__, "files": hasattr(self._chat, "state_dir"), "team": self._team}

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
        try:
            return self._chat.threads()
        except (OSError, hub.HubError):  # the hub is out of reach: the page tries again
            return []

    def messages(self, thread: str, after: int = 0) -> list[dict]:
        try:
            return self._chat.messages(thread, int(after)) if local.THREAD.match(str(thread)) else []
        except (OSError, hub.HubError):
            return []

    def since(self, after: int = 0, wait: bool = False) -> list[dict]:
        """Everything new. On a team, with `wait`, it waits for the hub (a long poll), so a teammate's message shows within a second."""
        try:
            return self._chat.since(int(after), wait=hub.WAIT_S if wait else 0) if self._team else self._chat.since(int(after))
        except (OSError, hub.HubError):
            return []

    def send(self, thread: str, text: str, project: str = "", files: list | None = None, group: str = "") -> dict:
        """`project`: the repo a new thread is filed under; `group`: on a team, the group a new thread belongs to. `files`: names already
        attached with `attach`; the message says where Claude Code finds them. Solo, every message is to Kiln; on a team, people also
        talk to each other, so only what says @kiln is."""
        names = [local.safe_name(str(f)) for f in (files or [])][:MAX_FILES]
        text = str(text).strip()
        if not local.THREAD.match(str(thread)) or not (text or names):
            return {"ok": False, "error": "Nothing to send."}
        if self._team:
            return self._hub("post", thread=thread, text=text[: local.MAX_TEXT], project=str(project), group=str(group))
        if names:
            text = f"{text}\n\nAttached (in /uploads): {', '.join(names)}".strip()
        known = {p["name"] for p in self._projects}
        self._chat.post(thread, self._person, local.addressed(text), project=project if project in known else "")
        return {"ok": True}

    # ---- a team's groups and people (hub.py, team.py); solo there are none
    def _hub(self, op: str, get: bool = False, **args) -> dict:
        if not self._team:
            return {"ok": False, "error": "Groups and people are for a team: pick Join a team in Settings."}
        try:
            return {"ok": True, "result": self._chat.get(op, **args) if get else self._chat.call(op, **args)}
        except (OSError, hub.HubError) as exc:
            return {"ok": False, "error": str(exc) or "The hub is out of reach."}

    def groups(self) -> dict:
        return self._hub("groups", get=True)

    def people(self) -> dict:
        return self._hub("people", get=True)

    def sections(self) -> dict:
        return self._hub("sections", get=True)

    def save_sections(self, sections: list) -> dict:
        return self._hub("sections", sections=list(sections))

    def create_group(self, name: str, repos: str) -> dict:
        return self._hub(
            "group", name=str(name), repos=[r.strip() for r in str(repos).replace("\n", ",").split(",") if r.strip()]
        )

    def add_member(self, group: str, login: str, role: str = "member") -> dict:
        return self._hub("member.add", group=str(group), login=str(login), role=str(role))

    def remove_member(self, group: str, login: str, repos: bool = False) -> dict:
        return self._hub("member.remove", group=str(group), login=str(login), repos=bool(repos))

    def repo_access(self, group: str, login: str) -> dict:
        return self._hub("access", get=True, group=str(group), login=str(login))

    def invite_repos(self, group: str, login: str) -> dict:
        """Only on the owner's press: the hub asks GitHub to invite this person to the group's repositories, with push access."""
        return self._hub("repos.invite", group=str(group), login=str(login))

    def invite(self, email: str) -> dict:
        return self._hub("invite", email=str(email))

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
