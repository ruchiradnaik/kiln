"""`factory setup`: the setup page, in your browser. Nothing is typed in a terminal. It checks the machine, signs you in (Claude and Codex, your own
accounts, through their own browser logins), takes the repos, people and chat platform, writes factory.toml and the 0600 secrets file, and
starts the factory. Served on 127.0.0.1 only; every call needs a random per-run token, so a web page you happen to visit cannot drive it.

Not run against the real `claude setup-token` / `codex login` yet: how they print their result is taken from their docs."""

from __future__ import annotations

import json
import os
import pty
import re
import secrets
import shutil
import subprocess
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path

from . import config, signin, wizard
from .sandbox import runner

TOKEN_RE = re.compile(r"sk-ant-oat01-[A-Za-z0-9_\-]+")
MAX_LINES = 400


class Job:
    """One background command with its output lines. `pty` gives the command a terminal (sign-in commands want one)."""

    def __init__(self, argv: list[str], env: dict, use_pty: bool = False, on_line=None, cwd=None):
        self.lines: list[str] = []
        self.running = True
        self.code: int | None = None
        self._on_line = on_line
        if use_pty:
            self._master, slave = pty.openpty()
            self.proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, cwd=cwd, close_fds=True)  # noqa: S603
            os.close(slave)
            self._read = lambda: os.read(self._master, 4096).decode(errors="replace")
        else:
            self._master = None
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env=env,
                cwd=cwd,
                text=True,
                bufsize=1,
            )  # noqa: S603
            self._read = lambda: self.proc.stdout.readline()
        threading.Thread(target=self._pump, daemon=True).start()

    def _pump(self) -> None:
        buf = ""
        while True:
            try:
                chunk = self._read()
            except OSError:
                chunk = ""
            if not chunk:
                break
            buf += chunk
            *done, buf = re.split(r"[\r\n]+", buf)
            for ln in done:
                self._add(ln)
        if buf:
            self._add(buf)
        self.code = self.proc.wait()
        self.running = False

    def _add(self, line: str) -> None:
        line = re.sub(r"\x1b\[[0-9;?]*[A-Za-z]", "", line).strip()
        if not line:
            return
        if self._on_line:
            line = self._on_line(line) or line
        self.lines = (self.lines + [line])[-MAX_LINES:]

    def send(self, text: str) -> None:
        if self._master is not None:
            os.write(self._master, (text + "\n").encode())
        elif self.proc.stdin:
            self.proc.stdin.write(text + "\n")
            self.proc.stdin.flush()

    def stop(self) -> None:
        if self.running:
            self.proc.terminate()


class Api:
    """Everything the page can do. Plain methods on dicts, so they are tested without a browser."""

    def __init__(self, cfg_path: str | Path, env=None, which=shutil.which, execute=subprocess.run, spawn=Job):
        self.cfg_path, self.env, self.which, self.execute, self.spawn = (
            Path(cfg_path).resolve(),
            env or os.environ,
            which,
            execute,
            spawn,
        )
        self.state_dir = self.cfg_path.parent / ".factory-state"
        self.jobs: dict[str, Job] = {}
        signin.load(self.state_dir, self.env)

    def status(self, _=None) -> dict:
        signin.load(self.state_dir, self.env)
        codex = runner.reviewer_auth("codex", self.env)
        return {
            "checks": [{"ok": ok, "what": what} for ok, what in wizard.checks(self.env, self.which, self.execute)],
            "claude": bool(runner.reviewer_auth("claude", self.env)),
            "codex": {"installed": bool(self.which("codex")), "signed_in": bool(codex)},
            "saved": signin.saved(self.state_dir),
            "config": str(self.cfg_path),
            "config_exists": self.cfg_path.exists(),
            "jobs": {k: {"running": j.running, "code": j.code, "lines": j.lines[-60:]} for k, j in self.jobs.items()},
        }

    def _start(self, name: str, argv: list[str], **kw) -> dict:
        old = self.jobs.get(name)
        if old and old.running:
            return {"ok": False, "error": f"{name} is already running"}
        self.jobs[name] = self.spawn(argv, {**self.env}, **kw)
        return {"ok": True}

    def login(self, body: dict) -> dict:
        who = body.get("who")
        if who == "claude":
            if not self.which("claude"):
                return {"ok": False, "error": "Claude Code is not installed: npm install -g @anthropic-ai/claude-code"}

            def grab(line: str):  # the token is saved the moment it is printed, and never shown
                m = TOKEN_RE.search(line)
                if m:
                    signin.save(self.state_dir, "CLAUDE_CODE_OAUTH_TOKEN", m.group(0))
                    return "Signed in. Token saved on this machine."
                return None

            return self._start("claude", ["claude", "setup-token"], use_pty=True, on_line=grab)
        if who == "codex":
            if not self.which("codex"):
                return {"ok": False, "error": "Codex is not installed: npm install -g @openai/codex"}
            return self._start("codex", ["codex", "login"], use_pty=True)
        return {"ok": False, "error": "unknown sign-in"}

    def paste_token(self, body: dict) -> dict:
        t = str(body.get("token", "")).strip()
        if not t:
            return {"ok": False, "error": "empty"}
        signin.save(self.state_dir, "CLAUDE_CODE_OAUTH_TOKEN", t)
        return {"ok": True}

    def job_input(self, body: dict) -> dict:
        j = self.jobs.get(str(body.get("job")))
        if not (j and j.running):
            return {"ok": False, "error": "nothing is waiting for input"}
        j.send(str(body.get("text", "")))
        return {"ok": True}

    def build_sandbox(self, _=None) -> dict:
        code = "from softwarefactory.sandbox import runner; raise SystemExit(runner.build())"
        return self._start("sandbox", [sys.executable, "-c", code])

    def save(self, body: dict) -> dict:
        """Validate, write factory.toml and the secrets. Nothing is written if anything is wrong."""
        a = body.get("answers", {})
        people = [x.strip() for x in str(a.get("triggerers", "")).replace("\n", ",").split(",") if x.strip()]
        repos = []
        for r in a.get("repos", []):
            path = Path(str(r.get("path", "")).strip()).expanduser().resolve()
            if not (path / ".git").exists():
                return {"ok": False, "error": f"{path} is not a git repository"}
            name = re.sub(r"[^\w-]", "-", str(r.get("name") or path.name))
            repos.append(
                {
                    "path": str(path),
                    "name": name,
                    "description": str(r.get("description", "")),
                    "test_command": str(r.get("test_command", "")),
                }
            )
        if not (people and repos):
            return {"ok": False, "error": "need at least one person and one repository"}
        plat = a.get("platform", "gchat")
        chat = a.get("chat", {})
        text = wizard.render(
            {**a, "triggerers": people, "repos": repos, "platform": plat, "chat": chat, "reviewer": a.get("reviewer", "claude")}
        )
        secs = {k: str(v).strip() for k, v in (body.get("secrets") or {}).items() if str(v).strip()}
        if plat == "gchat" and chat.get("space") and secs.get("webhook"):
            secs[wizard.webhook_env(chat["space"])] = secs.pop("webhook")
        secs.pop("webhook", None)
        tmp = self.cfg_path.with_suffix(".toml.new")
        tmp.write_text(text)
        try:
            config.load(tmp)
        except config.ConfigError as exc:
            tmp.unlink()
            return {"ok": False, "error": str(exc)}
        try:
            for k, v in secs.items():
                signin.save(self.state_dir, k, v)
        except ValueError as exc:
            tmp.unlink()
            return {"ok": False, "error": str(exc)}
        tmp.replace(self.cfg_path)
        return {"ok": True, "path": str(self.cfg_path)}

    def start(self, _=None) -> dict:
        if not self.cfg_path.exists():
            return {"ok": False, "error": "save the settings first"}
        env = {**self.env}
        signin.load(self.state_dir, env)
        argv = [
            sys.executable,
            "-c",
            "import sys; from softwarefactory.cli import main; sys.exit(main(sys.argv[1:]))",
            "-c",
            str(self.cfg_path),
            "serve",
        ]
        old = self.jobs.get("factory")
        if old and old.running:
            return {"ok": False, "error": "already running"}
        self.jobs["factory"] = self.spawn(argv, env, cwd=str(self.cfg_path.parent))
        return {"ok": True}

    def stop(self, _=None) -> dict:
        if "factory" in self.jobs:
            self.jobs["factory"].stop()
        return {"ok": True}


def page(token: str) -> bytes:
    html = (resources.files("softwarefactory") / "setup.html").read_text()
    return html.replace("__TOKEN__", token).encode()


def make_server(api: Api, port: int = 0) -> tuple[ThreadingHTTPServer, str]:
    token = secrets.token_urlsafe(24)
    routes = {"/api/login": api.login, "/api/paste-token": api.paste_token, "/api/input": api.job_input, "/api/build-sandbox": api.build_sandbox,
              "/api/save": api.save, "/api/start": api.start, "/api/stop": api.stop}  # fmt: skip

    class H(BaseHTTPRequestHandler):
        def _ok(self) -> bool:  # local host name and the run's token: stops DNS-rebinding and other sites' requests
            host = self.headers.get("Host", "")
            return host in (f"127.0.0.1:{self.server.server_address[1]}", f"localhost:{self.server.server_address[1]}")

        def _send(self, code: int, body: bytes, kind="application/json") -> None:
            self.send_response(code)
            self.send_header("Content-Type", kind)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self):  # noqa: N802
            if not self._ok():
                return self._send(403, b"{}")
            if self.path.startswith("/api/status"):
                if self.headers.get("X-Token") != token:
                    return self._send(403, b"{}")
                return self._send(200, json.dumps(api.status()).encode())
            if self.path.split("?")[0] == "/" and self.path.endswith(f"t={token}"):
                return self._send(200, page(token), "text/html; charset=utf-8")
            self._send(404, b"{}")

        def do_POST(self):  # noqa: N802
            if not self._ok() or self.headers.get("X-Token") != token or self.path not in routes:
                return self._send(403, b"{}")
            n = min(int(self.headers.get("Content-Length") or 0), 100_000)
            try:
                out = routes[self.path](json.loads(self.rfile.read(n) or b"{}"))
            except (ValueError, KeyError, TypeError) as exc:
                out = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
            self._send(200, json.dumps(out).encode())

        def log_message(self, *a):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", port), H)
    return server, f"http://127.0.0.1:{server.server_address[1]}/?t={token}"


def run(cfg_path: str) -> int:
    api = Api(cfg_path)
    server, url = make_server(api)
    print(
        f"factory setup: {url}\n(opening your browser; closing this stops the setup page and any factory you started from it)",
        flush=True,
    )
    webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    api.stop()
    return 0
