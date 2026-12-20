"""This computer: the chat for people with no chat app (PLAN_TEAM_CHAT.md C0). The Kiln app is the chat. It writes the person's messages
to the chat tables in `<state_dir>/chat.db` (SQLite); `kiln serve` reads them, answers, and writes Kiln's replies to the same tables.
Nothing listens on a port and no web page is served: only programs on this machine, running as this user, can read or write the file.

Every message the person sends is addressed to Kiln, as an `@kiln` mention is in Slack. The ops thread (`local/sched-<name>`) carries
scheduled posts, incidents and release notices."""

from __future__ import annotations

import re
import time
from pathlib import Path

from .chat import Message
from .config import ConfigError
from .db import Db, SqlChat

CHANNEL = "local"
KILN = "kiln"  # the author of everything Kiln and the twins post
MAX_TEXT = 8000
THREAD = re.compile(r"^[\w-]{1,64}$")
NOTICE = re.compile(r"^Kiln v\d+\.\d+\.\d+ is out")


def person(cfg) -> str:
    """Who chats on this machine: `[local] user`, else the first of `triggerers`."""
    who = cfg.chat.get("user") if cfg.chat_platform in ("local", "kiln") else ""
    who = who or next(iter(cfg.triggerers), "")
    if not who:
        raise ConfigError(
            f"[{cfg.chat_platform}] user (or a first entry in triggerers) names the person who chats on this machine"
        )
    return who


def store(state_dir: str | Path, clock=time.time) -> SqlChat:
    chat = SqlChat(Db(f"sqlite:///{Path(state_dir).as_posix()}/chat.db"), clock)
    chat.state_dir = Path(state_dir)
    return chat


def uploads_dir(chat: SqlChat, thread: str) -> Path | None:
    """`<state_dir>/uploads/<thread>/`: a thread's attachments. None for a thread id that is not one of ours."""
    if not THREAD.match(thread) or not hasattr(chat, "state_dir"):
        return None
    folder = chat.state_dir / "uploads" / thread
    return folder if folder.is_dir() else None


def safe_name(name: str) -> str:
    """A file name with no folders and nothing odd in it, so an attachment lands only in its thread's folder."""
    name = re.sub(r"[^\w.+-]", "_", Path(name).name).lstrip(".") or "file"
    return name[:120]


def addressed(text: str) -> str:
    """The person's words as Kiln reads them: always addressed to Kiln."""
    text = text.strip()[:MAX_TEXT]
    return text if re.match(r"^\s*<?@(kiln|factory)\b", text, re.I) else f"@kiln {text}"


def message(row: dict, platform: str = CHANNEL) -> Message:
    bot = row["author"] == KILN
    return Message(platform, platform, row["thread"], "factory" if bot else row["author"], row["text"], bot)


class LocalAdapter:
    platform = "local"
    max_text = 20_000  # the app shows a long answer whole; Slack's limit does not apply here

    def __init__(self, chat: SqlChat):
        self.chat = chat

    def post(self, channel: str, thread: str, text: str) -> None:
        self.chat.post(thread, KILN, text, "notice" if NOTICE.match(text) else "text")

    def project(self, thread: str) -> str:
        return self.chat.project(thread)

    def file(self, thread: str, project: str) -> None:
        self.chat.file(thread, project)

    def refile(self, repo_of) -> None:
        """Threads with no project, filed under the repo their conversation already works in (`repo_of(thread)`)."""
        for t in self.chat.threads(limit=10_000):
            if not t["project"] and (repo := repo_of(t["id"])):
                self.chat.file(t["id"], repo)

    def uploads(self, thread: str) -> Path | None:
        """The folder of files the person attached in this thread, if any (mounted read-only at /uploads for Claude Code)."""
        folder = uploads_dir(self.chat, thread)
        return folder if folder and any(folder.iterdir()) else None

    def step(self, channel: str, thread: str, text: str) -> None:
        """One step Claude Code is taking ("Reading app/orders.py"), shown live under the person's message."""
        self.chat.post(thread, KILN, text, "step")

    def history(self, channel: str, thread: str) -> list[Message]:
        return [message(r, self.platform) for r in self.chat.messages(thread) if r["kind"] != "step"]

    def record(self, m: Message) -> None:  # the app already wrote the person's message
        pass

    def unhandled(self) -> list[Message]:
        """The person's messages `kiln serve` has not handled yet, oldest first. Each is marked handled as it is returned, so a restart
        never answers one twice. shortcut: a message whose handling crashed is not retried; retry it if that ever loses work."""
        rows = self.chat.since(self.chat.cursor("serve"))
        if rows:
            self.chat.cursor("serve", rows[-1]["seq"])
        return [message(r, self.platform) for r in rows if r["author"] != KILN]
