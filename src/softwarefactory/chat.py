"""Chat adapters. One interface; Slack, Microsoft Teams and Google Chat plug in behind it, each reached over its MCP server. The adapter
only reads and posts and catches the trigger; it holds no policy. `McpChatAdapter` is generic: the tool names of a platform's MCP server
are configuration (see OPEN_QUESTIONS.md), so no platform is special-cased in code."""

from __future__ import annotations

import json
import re
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from .actors import Actor, from_login
from .triggers import Trigger, parse_chat_trigger

PLATFORMS = ("slack", "teams", "gchat")


@dataclass(frozen=True)
class Message:
    platform: str
    channel: str
    thread: str
    user: str
    text: str
    user_is_bot: bool = False


class ChatAdapter(Protocol):
    platform: str

    def post(self, channel: str, thread: str, text: str) -> None: ...
    def history(self, channel: str, thread: str) -> list[Message]: ...


def trigger_from(msg: Message, bot: str = "factory") -> Trigger | None:
    """`@factory build X` in a channel or thread. The thread of the message becomes the task's thread."""
    req = parse_chat_trigger(msg.text, bot)
    if req is None:
        return None
    actor = Actor("bot", msg.user) if msg.user_is_bot else from_login(msg.user)
    return Trigger("chat", f"{msg.platform}:{msg.channel}:{msg.thread}", req, actor, f"{msg.channel}/{msg.thread}")


def trigger_from_reaction(
    proposal: Message, user: str, emoji: str, approve=("white_check_mark", "+1", "rocket")
) -> Trigger | None:
    """A reaction on a twin's proposal starts the task it proposes. Only the reaction counts; the proposal text is the request."""
    if emoji not in approve:
        return None
    return Trigger(
        "chat",
        f"{proposal.platform}:{proposal.channel}:{proposal.thread}",
        proposal.text,
        from_login(user),
        f"{proposal.channel}/{proposal.thread}",
    )


class McpChatAdapter:
    """Posts and reads through MCP tool calls: `call(tool_name, arguments) -> result`. `tools` maps our verbs to the server's tool names."""

    def __init__(self, platform: str, call: Callable[[str, dict], object], tools: dict[str, str]):
        if platform not in PLATFORMS:
            raise ValueError(f"unknown chat platform {platform!r}: one of {', '.join(PLATFORMS)}")
        missing = {"post", "history"} - set(tools)
        if missing:
            raise ValueError(f"tools must name the server's {', '.join(sorted(missing))} tool")
        self.platform, self._call, self._tools = platform, call, tools

    def post(self, channel: str, thread: str, text: str) -> None:
        self._call(self._tools["post"], {"channel": channel, "thread": thread, "text": text})

    def history(self, channel: str, thread: str) -> list[Message]:
        rows = self._call(self._tools["history"], {"channel": channel, "thread": thread}) or []
        return [Message(self.platform, channel, thread, r["user"], r["text"], bool(r.get("bot"))) for r in rows]


class LoggedAdapter:
    """Chat platforms rarely let a bot read a thread back, so every message the factory sees or posts is kept in a local thread log.
    A platform adapter inherits this and only adds `post`."""

    platform = ""

    def __init__(self, log_dir: str | Path):
        self.log_dir = Path(log_dir)

    def _log(self, channel: str, thread: str) -> Path:
        return self.log_dir / (re.sub(r"[^\w-]", "_", f"{channel}-{thread}") + ".jsonl")

    def record(self, m: Message) -> None:
        self.log_dir.mkdir(parents=True, exist_ok=True)
        with open(self._log(m.channel, m.thread), "a") as f:
            f.write(json.dumps({"user": m.user, "text": m.text, "bot": m.user_is_bot}) + "\n")

    def history(self, channel: str, thread: str) -> list[Message]:
        try:
            rows = [json.loads(x) for x in self._log(channel, thread).read_text().splitlines() if x]
        except FileNotFoundError:
            return []
        return [Message(self.platform, channel, thread, r["user"], r["text"], r["bot"]) for r in rows]


@dataclass
class Platform:
    """One chat platform, ready to run: where it listens, how a request is verified and read, and how the factory posts back. Google
    Chat, Slack and Teams each build one of these (`platforms.build`); nothing else in the factory knows which one it is."""

    name: str
    path: str  # the URL path the platform calls
    adapter: ChatAdapter  # also has `record`
    http: Callable[
        [dict, bytes], tuple[int, bytes, Message | None]
    ]  # (lower-cased headers, body) -> (status, reply body, message)
    ops: Callable[[str], str]  # "<channel>/<thread>" for scheduled and incident posts named `x`, or "" when none is configured
    port: int = 8080
    host: str = "127.0.0.1"
    get: dict = field(
        default_factory=dict
    )  # path -> (query dict) -> (status, page): browser redirects, e.g. Slack's "Add to Slack"


class ThreadNotifier:
    """The pipeline's Notifier on top of any ChatAdapter: every post lands in the task's own thread."""

    def __init__(self, adapter: ChatAdapter):
        self.adapter = adapter

    def post(self, task, text: str) -> None:
        """A failed post is logged and never raised: losing a chat message must not lose the task's state."""
        channel, _, thread = task.trigger["thread"].partition("/")
        try:
            self.adapter.post(channel, thread, text)
        except Exception as exc:  # noqa: BLE001
            print(
                f"factory: could not post to {task.trigger['thread'] or '(no thread)'}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
