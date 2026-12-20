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
    who = cfg.chat.get("user") if cfg.chat_platform == "local" else ""
    who = who or next(iter(cfg.triggerers), "")
    if not who:
        raise ConfigError("[local] user (or a first entry in triggerers) names the person who chats on this machine")
    return who


def store(state_dir: str | Path, clock=time.time) -> SqlChat:
    return SqlChat(Db(f"sqlite:///{Path(state_dir).as_posix()}/chat.db"), clock)


def addressed(text: str) -> str:
    """The person's words as Kiln reads them: always addressed to Kiln."""
    text = text.strip()[:MAX_TEXT]
    return text if re.match(r"^\s*<?@(kiln|factory)\b", text, re.I) else f"@kiln {text}"


def message(row: dict) -> Message:
    bot = row["author"] == KILN
    return Message("local", CHANNEL, row["thread"], "factory" if bot else row["author"], row["text"], bot)


class LocalAdapter:
    platform = "local"
    max_text = 20_000  # the app shows a long answer whole; Slack's limit does not apply here

    def __init__(self, chat: SqlChat):
        self.chat = chat

    def post(self, channel: str, thread: str, text: str) -> None:
        self.chat.post(thread, KILN, text, "notice" if NOTICE.match(text) else "text")

    def step(self, channel: str, thread: str, text: str) -> None:
        """One step Claude Code is taking ("Reading app/orders.py"), shown live under the person's message."""
        self.chat.post(thread, KILN, text, "step")

    def history(self, channel: str, thread: str) -> list[Message]:
        return [message(r) for r in self.chat.messages(thread) if r["kind"] != "step"]

    def record(self, m: Message) -> None:  # the app already wrote the person's message
        pass

    def unhandled(self) -> list[Message]:
        """The person's messages `kiln serve` has not handled yet, oldest first. Each is marked handled as it is returned, so a restart
        never answers one twice. shortcut: a message whose handling crashed is not retried; retry it if that ever loses work."""
        rows = self.chat.since(self.chat.cursor("serve"))
        if rows:
            self.chat.cursor("serve", rows[-1]["seq"])
        return [message(r) for r in rows if r["author"] != KILN]
