"""Updates: is a newer Kiln released, and install it the way the installer did (`uv tool install` from the release's tag).

The check asks GitHub for the latest release and sends nothing about this machine or its people. It runs when the setup window opens
(and every 6 hours while it is open) and at most once a day in `kiln serve`, which says it once per release in chat: unasked in the ops
thread when there is one (the local chat always has one), else to each person in the thread where they next talk to Kiln.

On Windows a running kiln.exe cannot be replaced, so the install starts in its own process after Kiln exits.
shortcut: the Windows path is not run in CI (only the argv is tested); run it by hand before a release that changes it."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import __version__, net

REPO = "ruchiradnaik/kiln"
LATEST = f"https://api.github.com/repos/{REPO}/releases/latest"
DAY = 86_400
WINDOWS = os.name == "nt"  # a constant, so tests can take the other path without faking os.name (pathlib reads it)


def _fetch(url: str) -> dict:
    req = urllib.request.Request(url, headers={"Accept": "application/vnd.github+json", "User-Agent": "kiln"})
    with net.urlopen(req, timeout=5) as r:  # noqa: S310 - fixed https URL
        return json.load(r)


def latest(fetch=_fetch) -> str:
    """The latest release's tag, such as "v1.2.0", or "" when GitHub cannot be asked (offline, rate limited)."""
    try:
        tag = str(fetch(LATEST).get("tag_name", ""))
    except (OSError, ValueError):
        return ""
    return tag if re.fullmatch(r"v\d+\.\d+\.\d+", tag) else ""


def _parts(v: str) -> tuple[int, ...]:
    return tuple(int(x) for x in re.findall(r"\d+", v)[:3])


def newer(tag: str, current: str = __version__) -> bool:
    return bool(tag) and _parts(tag) > _parts(current)


def notes_url(tag: str) -> str:
    return f"https://github.com/{REPO}/releases/tag/{tag}"


def from_installer(prefix: str = sys.prefix) -> bool:
    """True when this Kiln is the one the installer made (a uv tool environment named kiln), not a source checkout."""
    p = Path(prefix)
    return p.name == "kiln" and p.parent.name == "tools"


def uv(which=shutil.which, home: Path | None = None) -> str:
    """uv's path. The desktop app may start with a PATH that lacks ~/.local/bin, where uv's installer puts it."""
    home = home or Path.home()
    for c in (which("uv"), home / ".local/bin/uv", home / ".local/bin/uv.exe", home / ".cargo/bin/uv"):
        if c and Path(c).is_file():
            return str(c)
    return ""


def install_argv(tag: str, uv_path: str) -> list[str]:
    """The installer's own install command, for this release."""
    return [uv_path, "tool", "install", "--force", "--python", "3.13", f"git+https://github.com/{REPO}@{tag}"]


def why_not(tag: str, uv_path: str, prefix: str = sys.prefix) -> str:
    """Why this Kiln cannot update itself to `tag`, or "" when it can."""
    if not newer(tag):
        return f"Kiln {__version__} is the latest release." if tag else "Could not ask GitHub for the latest release."
    if not from_installer(prefix):
        return "This Kiln runs from a source checkout: update it with git pull."
    if not uv_path:
        return "uv is not on this machine: run the install command from https://kiln.ruchiradnaik.dev again."
    return ""


def after_exit(argv: list[str], then: list[str] | None = None, spawn=subprocess.Popen) -> None:
    """Windows: wait for this process to exit, install, then start `then` (the Kiln app), in a detached cmd of its own."""
    line = f"timeout /t 3 /nobreak >nul & {subprocess.list2cmdline(argv)}"
    if then:
        line += f' && start "" {subprocess.list2cmdline(then)}'
    flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    spawn(["cmd", "/c", line], creationflags=flags, close_fds=True)


def run(out=print, fetch=_fetch, which=shutil.which, call=subprocess.call, spawn=subprocess.Popen) -> int:
    """`kiln update`."""
    tag = latest(fetch)
    uv_path = uv(which)
    if msg := why_not(tag, uv_path):
        out(msg)
        return 0 if tag and not newer(tag) else 1
    out(f"Updating Kiln {__version__} to {tag} ({notes_url(tag)})")
    if WINDOWS:
        after_exit(install_argv(tag, uv_path), spawn=spawn)
        out("The update installs in a moment, once this command exits. Then reopen Kiln.")
        return 0
    if call(install_argv(tag, uv_path)) != 0:
        out("The update failed: the output above says why. Kiln is unchanged.")
        return 1
    out(f"Updated to {tag}. Restart Kiln (the app, or kiln serve), then press Build sandbox image in kiln setup.")
    return 0


class Notice:
    """For `kiln serve`: the line to add when a person talks to Kiln and a newer release is out. Each person hears it once per release;
    GitHub is asked at most once a day. State: {"checked": time, "latest": tag, "told": {tag: [person, ...]}}."""

    def __init__(self, path: Path, fetch=_fetch, now=time.time):
        self.path, self.fetch, self.now = Path(path), fetch, now
        try:
            self.state = json.loads(self.path.read_text())
        except (OSError, ValueError):
            self.state = {}

    def for_person(self, person: str) -> str:
        if "checked" not in self.state or self.now() - self.state["checked"] >= DAY:
            self.state["checked"], self.state["latest"] = self.now(), latest(self.fetch) or self.state.get("latest", "")
            self._save()
        tag = self.state.get("latest", "")
        told = self.state.setdefault("told", {}).setdefault(tag, [])
        if not newer(tag) or person in told:
            return ""
        told.append(person)
        self._save()
        return (
            f"Kiln {tag} is out (this is {__version__}). To update, open the Kiln app and press Update, or run `kiln update`. "
            f"What is new: {notes_url(tag)}"
        )

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.state))
