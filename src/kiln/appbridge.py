"""`kiln app-bridge`: the Kiln desktop app's engine (PLAN_DESKTOP_APP.md). The Tauri shell starts this process and passes every call
its pages make as one JSON line on stdin; the answer goes back as one JSON line on stdout:

    in   {"id": 7, "window": "settings" | "chat" | "app", "method": "status", "args": []}
    out  {"id": 7, "result": ...}            or  {"id": 7, "error": "..."}
    out  {"effect": "open" | "show" | "hide" | "quit" | "restart", "window": "chat" | "settings"}   (any time)

The calls go to the same `desktop.Bridge` (the setup pages) and `chatwin.ChatBridge` (the chat) that the pywebview windows use, so
both shells run one engine. What those classes do to windows becomes an effect line, and the shell does it. Secrets stay in Python:
nothing that reaches the shell or a page carries one. When stdin closes (the app quit), Kiln is stopped."""

from __future__ import annotations

import json
import os
import sys
import threading
from concurrent.futures import ThreadPoolExecutor

from . import desktop


class Window:
    """What `desktop.Bridge` does to a window, said to the shell instead."""

    def __init__(self, name: str, effect):
        self.name, self._effect = name, effect
        self.events = type("Events", (), {"closed": _Hook(), "closing": _Hook()})()

    def show(self):
        self._effect("show", self.name)

    def hide(self):
        self._effect("hide", self.name)

    def destroy(self):
        self._effect("quit", self.name)


class _Hook(list):
    def __iadd__(self, fn):
        self.append(fn)
        return self


class AppBridge:
    def __init__(self, cfg_path: str, out=None):
        self.out, self.lock, self.chat = out or sys.stdout, threading.Lock(), None
        self.debug = bool(os.environ.get("KILN_APP_DEBUG"))  # every call, to stderr (the app's ~/.kiln/app.log)
        self.api = desktop.Api(cfg_path)
        self.bridge = desktop.Bridge(self.api)
        self.bridge._window = Window("settings", self.effect)
        self.api.relaunch = self._restart  # the shell restarts the whole app; there is no Python window to exec over
        opener = self.bridge._open_chat
        self.bridge._open_chat = lambda webview=None: opener(self)  # `self` stands in for pywebview: create_window below

    # ---- what desktop.Bridge calls on "webview"
    def create_window(self, title: str, **kw):
        self.chat = kw["js_api"]
        self.effect("open", "chat")
        return Window("chat", self.effect)

    def effect(self, kind: str, window: str = "") -> None:
        self.send({"effect": kind, "window": window})

    def _restart(self, _=None) -> dict:
        self.api.stop()
        self.effect("restart")
        return {"ok": True}

    def send(self, obj: dict) -> None:
        with self.lock:
            self.out.write(json.dumps(obj) + "\n")
            self.out.flush()

    # ---- calls
    def boot(self) -> dict:
        """What the shell asks first: is this the chat app (set up with This computer), and, if so, start Kiln and open the chat."""
        chat_first = self.api.cfg_path.exists() and self.api.local_chat() is not None
        if chat_first:
            self.bridge.start()
        return {"chat_first": chat_first}

    def call(self, window: str, method: str, args: list):
        if self.debug:
            print(f"kiln app-bridge: {window}.{method}", file=sys.stderr, flush=True)
        if window == "app" and method == "boot":
            return self.boot()
        target = self.chat if window == "chat" else self.bridge
        fn = getattr(target, method, None) if target is not None and not method.startswith("_") else None
        if not callable(fn):
            raise LookupError(f"{window} has no call {method!r}")
        return fn(*args)

    def handle(self, line: str) -> None:
        try:
            req = json.loads(line)
            rid = req["id"]
        except (ValueError, KeyError, TypeError):
            return
        try:
            self.send(
                {
                    "id": rid,
                    "result": self.call(str(req.get("window", "")), str(req.get("method", "")), list(req.get("args") or [])),
                }
            )
        except Exception as exc:  # noqa: BLE001 - the page says why; the bridge keeps answering
            self.send({"id": rid, "error": f"{type(exc).__name__}: {exc}"})

    def serve(self, lines) -> int:
        """Calls run side by side (a sign-in or a machine check must not hold up the chat). At end of input, Kiln is stopped."""
        with ThreadPoolExecutor(max_workers=8) as pool:
            for line in lines:
                if line.strip():
                    pool.submit(self.handle, line)
        self.api.stop()
        return 0


def main(cfg_path: str) -> int:
    real = sys.stdout
    sys.stdout = sys.stderr  # anything else that prints must not corrupt the answer stream
    return AppBridge(cfg_path, real).serve(sys.stdin)
