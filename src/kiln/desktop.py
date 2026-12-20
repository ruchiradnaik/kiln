"""`kiln setup`: the setup wizard, a desktop window on this machine (pywebview: the OS's own web view inside a native window). No web
server, no port, no browser: the page is loaded from a string and calls Python through the web view's in-process bridge, so secrets typed
into it go straight to the 0600 secrets file. It checks the machine, signs you in (Claude and Codex, your own accounts, through
their own login commands), takes the repos, people and chat platform, writes kiln.toml and starts Kiln. With the local chat
(This computer), Kiln is the chat app: the chat opens in a second window of its own, also loaded from a string (chatwin.py).

Not run against the real `claude setup-token` / `codex login` yet: how they print their result is taken from their docs."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import threading
import tomllib
from pathlib import Path

from . import __version__, chatwin, config, hostagent, hub, local, onboard, signin, slack, updates, wizard
from .sandbox import runner

TOKEN_RE = re.compile(r"sk-ant-oat01-[A-Za-z0-9_\-]+")
MAX_LINES = 400
START_ENV = "KILN_START_AFTER_UPDATE"


class Job:
    """One background command with its output lines. `pty` gives the command a terminal (sign-in commands want one)."""

    def __init__(self, argv: list[str], env: dict, use_pty: bool = False, on_line=None, cwd=None):
        self.lines: list[str] = []
        self.running = True
        self.code: int | None = None
        self._on_line = on_line
        if use_pty and os.name != "nt":
            import fcntl
            import pty
            import struct
            import termios

            self._master, slave = pty.openpty()
            # a wide terminal, so a sign-in token is printed on one line (an 80-column wrap cut the saved token short)
            fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH", 50, 1000, 0, 0))
            self.proc = subprocess.Popen(argv, stdin=slave, stdout=slave, stderr=slave, env=env, cwd=cwd, close_fds=True)  # noqa: S603
            self._slave = slave  # kept open until the output is drained: macOS drops unread pty output once the last slave closes
            self._read = self._read_pty
        else:  # pipes; on Windows (no pty) a sign-in command is told the terminal is wide, for the same reason
            self._master = None
            self.proc = subprocess.Popen(
                argv,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                env={**env, "COLUMNS": "1000"} if use_pty else env,
                cwd=cwd,
                text=True,
                bufsize=1,
            )  # noqa: S603
            self._read = lambda: self.proc.stdout.readline()
        threading.Thread(target=self._pump, daemon=True).start()

    def _read_pty(self) -> str:
        """The next output, or "" once the command has exited and nothing is left. A sign-in command prints its token and exits at
        once, so the last read must happen after the exit, not race it."""
        import select

        while True:
            ready, _, _ = select.select([self._master], [], [], 0.1)
            if ready:
                return os.read(self._master, 4096).decode(errors="replace")
            if self.proc.poll() is not None:
                os.close(self._slave)
                return ""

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
        self.state_dir = self.cfg_path.parent / config.state_dir_name(self.cfg_path.parent)
        self.jobs: dict[str, Job] = {}
        signin.load(self.state_dir, self.env)

    def status(self, _=None) -> dict:
        signin.load(self.state_dir, self.env)
        codex, rt = runner.reviewer_auth("codex", self.env), self.runtime()
        checks = wizard.checks(self.env, self.which, self.execute, rt)
        if rt == "host" and any(w.startswith("skills: installing") for _, w in checks) and "skills" not in self.jobs:
            self._start("skills", [sys.executable, "-m", "kiln.hostagent"])  # once per window: its output is in console.log
        claude = (
            hostagent.signed_in(self.env, self.execute, self.which) if rt == "host" else runner.reviewer_auth("claude", self.env)
        )
        return {
            "checks": [{"ok": ok, "what": what} for ok, what in checks],
            "claude": bool(claude),
            "runtime": rt,
            "codex": {"installed": bool(self.which("codex")), "signed_in": bool(codex)},
            "saved": signin.saved(self.state_dir),
            "config": str(self.cfg_path),
            "config_exists": self.cfg_path.exists(),
            "jobs": {k: {"running": j.running, "code": j.code, "lines": j.lines[-60:]} for k, j in self.jobs.items()},
        }

    def runtime(self) -> str:
        """Where agents run, from the saved settings (`agent_runtime`); host until they say otherwise."""
        try:
            return str(tomllib.loads(self.cfg_path.read_text()).get("agent_runtime", "host"))
        except (OSError, tomllib.TOMLDecodeError):
            return "host"

    def _remember(self, name: str, value: str) -> None:
        """Save a secret and use it from now on: `signin.load` never overwrites a set variable, so a new sign-in must replace the old
        value here too, or Kiln started next gets the stale one."""
        signin.save(self.state_dir, name, value)
        self.env[name] = value.strip()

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
                    self._remember("CLAUDE_CODE_OAUTH_TOKEN", m.group(0))
                    return "Signed in. Token saved on this machine."
                return None

            return self._start("claude", [self.which("claude") or "claude", "setup-token"], use_pty=True, on_line=grab)
        if who == "codex":
            if not self.which("codex"):
                return {"ok": False, "error": "Codex is not installed: npm install -g @openai/codex"}
            return self._start("codex", [self.which("codex") or "codex", "login"], use_pty=True)
        return {"ok": False, "error": "unknown sign-in"}

    def paste_token(self, body: dict) -> dict:
        t = str(body.get("token", "")).strip()
        if not t:
            return {"ok": False, "error": "empty"}
        self._remember("CLAUDE_CODE_OAUTH_TOKEN", t)
        return {"ok": True}

    def job_input(self, body: dict) -> dict:
        j = self.jobs.get(str(body.get("job")))
        if not (j and j.running):
            return {"ok": False, "error": "nothing is waiting for input"}
        j.send(str(body.get("text", "")))
        return {"ok": True}

    def build_sandbox(self, _=None) -> dict:
        code = "from kiln.sandbox import runner; raise SystemExit(runner.build())"
        return self._start("sandbox", [sys.executable, "-c", code])

    def _old(self) -> dict:
        """The existing config, parsed; empty when there is none or it does not parse (then Save starts afresh, the backup keeps it)."""
        try:
            return tomllib.loads(self.cfg_path.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            return {}

    def current(self, _=None) -> dict:
        return wizard.current(self._old())

    def save(self, body: dict) -> dict:
        """Validate, write kiln.toml and the secrets. Nothing is written if anything is wrong, and every refusal names the step and
        the field to fix. What the window does not show is kept from the existing file, and that file is kept as kiln.toml.bak."""

        def no(error: str, step: int, field: str) -> dict:
            return {"ok": False, "error": error, "step": step, "field": field}

        a = body.get("answers", {})
        people = [x.strip() for x in str(a.get("triggerers", "")).replace("\n", ",").split(",") if x.strip()]
        if not people:
            return no("Add at least one person who may start work.", 2, "people")
        repos = []
        for i, r in enumerate(a.get("repos", [])):
            path = Path(str(r.get("path", "")).strip()).expanduser().resolve()
            if not (path / ".git").exists():
                return no(f"{path} is not a git repository.", 2, f"repo:{i}")
            name = re.sub(r"[^\w-]", "-", str(r.get("name") or path.name))
            repos.append({"path": str(path), "name": name, "description": str(r.get("description", "")),
                          "test_command": str(r.get("test_command", "")), "log": str(r.get("log", "")).strip()})  # fmt: skip
        if not repos:
            return no("Add at least one repository.", 2, "repos")
        plat = a.get("platform", "gchat")
        chat = a.get("chat", {})
        secs = {k: str(v).strip() for k, v in (body.get("secrets") or {}).items() if str(v).strip()}
        if plat in PLATFORMS and plat != "local" and not str(chat.get("public_url", "")).strip().startswith("https://"):
            return no("Add the hub's public URL (https://...): the chat platform sends messages there.", 3, "public_url")
        if (
            plat == "kiln" and not str(chat.get("user", "")).strip()
        ):  # the operator's own name in the team chat, from their gh sign-in
            p = self.execute(["gh", "api", "user", "--jq", ".login"], capture_output=True, text=True, check=False, timeout=30)
            if p.returncode != 0 or not (p.stdout or "").strip():
                return no("Sign GitHub in first (gh auth login), or type your GitHub login.", 3, "user")
            chat = {**chat, "user": p.stdout.strip()}
        if plat == "gchat":
            space, hook = str(chat.get("space", "")).strip(), secs.pop("webhook", "")
            if hook and not space:
                return no(
                    "A webhook belongs to one space: add that space id (the part after spaces/ in the webhook URL).", 3, "space"
                )
            if hook:
                secs[wizard.webhook_env(space)] = hook
            has_way = (
                hook
                or secs.get("FACTORY_GCHAT_SERVICE_ACCOUNT")
                or self.env.get("FACTORY_GCHAT_SERVICE_ACCOUNT")
                or (space and self.env.get(wizard.webhook_env(space)))
            )
            if not has_way:
                return no(
                    "Google Chat needs a way to post: a space webhook URL (with its space id), or a service account key.",
                    3,
                    "webhook",
                )
        secs.pop("webhook", None)
        text = wizard.render(
            {**a, "triggerers": people, "repos": repos, "platform": plat, "chat": chat, "reviewer": "codex"},
            self._old(),
        )
        if sa := secs.get("FACTORY_GCHAT_SERVICE_ACCOUNT"):
            try:
                secs["FACTORY_GCHAT_SERVICE_ACCOUNT"] = json.dumps(json.loads(sa))  # one line, so it fits the secrets file
            except ValueError:
                return no("The service account key is not the JSON file Google gave you.", 3, "service_account")
        tmp = self.cfg_path.with_suffix(".toml.new")
        tmp.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text(text)
        try:
            config.load(tmp)
        except config.ConfigError as exc:
            tmp.unlink()
            return no(str(exc), 3 if "chat" in str(exc) or plat in str(exc) else 2, "")
        try:
            for k, v in secs.items():
                self._remember(k, v)
        except ValueError as exc:
            tmp.unlink()
            return no(str(exc), 3, "")
        if self.cfg_path.exists():
            shutil.copy2(self.cfg_path, self.cfg_path.with_suffix(".toml.bak"))
        tmp.replace(self.cfg_path)
        return {"ok": True, "path": str(self.cfg_path)}

    # ---- one-click chat setup (onboard.py): nothing here returns a secret
    def slack_create(self, body: dict) -> dict:
        """Create the Slack app from the manifest with a configuration token, save its secrets, return the "Add to Slack" URL."""
        public, tok = str(body.get("public_url", "")).strip(), str(body.get("config_token", "")).strip()
        if not (public.startswith("https://") and tok):
            return {"ok": False, "error": "need the hub's https URL and a Slack configuration token"}
        try:
            made = onboard.slack_create_app(tok, public, slack._api)
            for k, v in made["secrets"].items():
                self._remember(k, v)
        except (OSError, KeyError, ValueError) as exc:
            return {"ok": False, "error": f"Slack refused: {exc}"}
        return {"ok": True, "install_url": made["install_url"]}

    def teams_register(self, body: dict) -> dict:
        """Register the app and the Azure Bot with `az`, save the secret, write the package zip for the admin-consent upload."""
        public, group = str(body.get("public_url", "")).strip(), str(body.get("group", "")).strip()
        if not (public.startswith("https://") and group and self.which("az")):
            return {
                "ok": False,
                "error": "need the hub's https URL, an Azure resource group, and the az CLI signed in (az login)",
            }

        def run(argv):
            p = self.execute(argv, capture_output=True, text=True, check=False, timeout=300)
            return p.returncode, (p.stdout or "") + (p.stderr or "")

        try:
            made = onboard.teams_register(run, group, public)
        except (RuntimeError, KeyError, ValueError) as exc:
            return {"ok": False, "error": str(exc)}
        for k, v in made["secrets"].items():
            self._remember(k, v)
        pkg = self.state_dir / "teams-app.zip"
        pkg.parent.mkdir(parents=True, exist_ok=True)
        pkg.write_bytes(onboard.teams_package(made["app_id"], public))
        return {"ok": True, "app_id": made["app_id"], "tenant_id": made["tenant_id"], "package": str(pkg)}

    def start(self, _=None) -> dict:
        if not self.cfg_path.exists():
            return {"ok": False, "error": "save the settings first"}
        env = {**self.env}
        signin.load(self.state_dir, env)
        argv = [
            sys.executable,
            "-c",
            "import sys; from kiln.cli import main; sys.exit(main(sys.argv[1:]))",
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

    def local_chat(self):
        """(the chat, the person who chats here) when the Kiln app is the chat, else None: This computer (`chat_platform = "local"`,
        the chat tables), the hub on this machine (`"kiln"`, its API over loopback), or a team this person joined (its hub)."""
        try:
            cfg = config.load(self.cfg_path)
        except (config.ConfigError, OSError):
            cfg = None
        try:
            if cfg and cfg.chat_platform == "local":
                return local.store(cfg.state_dir), local.person(cfg)
            if cfg and cfg.chat_platform == "kiln":
                return hub.HubClient(*hub.operator_token(cfg, env=self.env)), local.person(cfg)
            signin.load(self.state_dir, self.env)
            if self.env.get(hub.TOKEN_ENV) and self.env.get(hub.URL_ENV):
                return hub.HubClient(self.env[hub.URL_ENV], self.env[hub.TOKEN_ENV]), self.env.get(hub.LOGIN_ENV, "")
        except (config.ConfigError, OSError, ValueError):
            pass
        return None

    def team_invite(self, b: dict) -> dict:
        """On the hub (Team hub saved): a one-time code for one person, valid a day, as `kiln team invite` prints it."""
        try:
            cfg = config.load(self.cfg_path)
        except config.ConfigError:
            cfg = None
        if cfg is None or cfg.chat_platform != "kiln":
            return {"ok": False, "error": "Save with Team hub first, then make invite codes."}
        try:
            code = hub.team(cfg).invite(str(b.get("email", "")), bool(b.get("trigger")))
        except ValueError as exc:
            return {"ok": False, "error": str(exc)}
        return {"ok": True, "code": code, "url": str(cfg.chat.get("public_url", ""))}

    def join_team(self, b: dict) -> dict:
        """Join a team (PLAN_TEAM_CHAT.md C1): spend the operator's invite code at the hub for this person's token, saved in the secrets
        file (0600). Who they are on GitHub is read from their own `gh` sign-in, never typed, so a repo invitation cannot go astray."""
        url = hub.check_url(b.get("url", ""))
        p = self.execute(["gh", "api", "user", "--jq", ".login"], capture_output=True, text=True, check=False, timeout=30)
        github = (p.stdout or "").strip()
        if p.returncode != 0 or not github:
            return {"ok": False, "error": "Sign GitHub in first (gh auth login), then join."}
        login, token = hub.join(url, str(b.get("code", "")), github)
        for name, value in ((hub.URL_ENV, url), (hub.TOKEN_ENV, token), (hub.LOGIN_ENV, login)):
            signin.save(self.state_dir, name, value)
            self.env[name] = value
        return {"ok": True, "login": login}

    # ---- updates (updates.py)
    def update_check(self, _=None) -> dict:
        tag = updates.latest()
        return {
            "current": __version__,
            "latest": tag,
            "newer": updates.newer(tag),
            "notes": updates.notes_url(tag) if tag else "",
        }

    def update(self, _=None) -> dict:
        """Install the latest release. Here it runs as the `update` job (its output in the console), then the page asks for `relaunch`.
        On Windows it installs after this window closes, then reopens the Kiln app."""
        tag = updates.latest()
        if why := updates.why_not(tag):
            return {"ok": False, "error": why}
        argv = updates.install_argv(tag)
        if updates.WINDOWS:
            self.stop()
            app = Path(os.environ.get("LOCALAPPDATA", "")) / "Kiln" / "Kiln.exe"  # the desktop app, else the older launcher
            updates.after_exit(argv, [str(app if app.exists() else Path(sys.argv[0]).with_name("kiln-app.exe"))])
            return {"ok": True, "closing": True}
        return self._start("update", argv)

    def relaunch(self, _=None) -> dict:
        """Start the updated Kiln in place of this one: the window reopens, and Kiln starts again if it was running."""
        was = bool(self.jobs.get("factory") and self.jobs["factory"].running)
        self.stop()
        exe = sys.argv[0] if Path(sys.argv[0]).is_file() else (self.which("kiln") or "kiln")
        os.execve(exe, [exe, "-c", str(self.cfg_path), "setup"], {**os.environ, **({START_ENV: "1"} if was else {})})
        return {"ok": True}  # not reached


# A fixed hostname that survives restarts: Kiln keeps this named Cloudflare tunnel running (tunnel.py).
TUNNEL_FIELD = ("tunnel", "Cloudflare tunnel token (optional, keeps the public URL stable)", True, "FACTORY_TUNNEL_TOKEN")


PUBLIC_FIELD = (
    "public_url",
    "Public URL of the hub (https://...)",
    False,
    None,
)  # T12: the hub's own endpoint; a tunnel only to test

# What each chat platform needs: (key, label, secret, secrets-file name). Secret fields are masked and never go into kiln.toml.
PLATFORMS = {
    "local": ("This computer (no chat app)", [
        "Nothing to set up: the Kiln app is the chat.",
        "After setup, press Start Kiln: the chat opens in a window of its own. Opening the Kiln app later starts Kiln and the chat.",
        "Only this computer can reach the page. Switch to Slack, Teams or Google Chat when your team wants in.",
    ], []),
    "kiln": ("Team hub", [
        "This machine hosts the team chat: each teammate's Kiln app connects here, and Kiln works here.",
        "Give it an https address your team can reach: a Cloudflare tunnel to http://localhost:<port> (paste its token below) or an https proxy.",
        "Save and start, then make an invite code below for each person. They pick Join a team in their own setup window.",
    ], [PUBLIC_FIELD, ("user", "Your GitHub login (empty: read from gh)", False, None), TUNNEL_FIELD]),
    "gchat": ("Google Chat", [s.replace("<public_url>", "YOUR-HUB") for s in onboard.GCHAT_STEPS],
        [PUBLIC_FIELD, ("audience", "Google Cloud project number", False, None),
         ("service_account", "Service account key (the JSON file's contents), or leave empty and use a space webhook", True, "FACTORY_GCHAT_SERVICE_ACCOUNT"),
         ("space", "Space id (after spaces/): scheduled posts, and the space the webhook belongs to", False, None),
         ("webhook", "Space webhook URL (when your organisation blocks service account keys)", True, "webhook"), TUNNEL_FIELD]),
    "slack": ("Slack", [
        "At api.slack.com/apps, under Your App Configuration Tokens, generate a token and paste it below.",
        "Press Create the Slack app: Kiln makes it with every scope and event set.",
        "Press Add to Slack and allow it. The hub stores the bot token; invite the app to a channel.",
    ], [PUBLIC_FIELD, ("config_token", "Slack configuration token (used once, not saved)", True, None),
        ("channel", "Channel id for scheduled posts (optional)", False, None), TUNNEL_FIELD]),
    "teams": ("Microsoft Teams", [
        "Sign in to Azure on this machine (az login) and name a resource group.",
        "Press Register the Teams bot: Kiln creates the app, the Azure Bot and the Teams channel.",
        "Upload the app package it writes (teams-app.zip) in Teams, once, as an admin.",
    ], [PUBLIC_FIELD, ("group", "Azure resource group", False, None), ("app_id", "Microsoft app id (filled in by Register)", False, None),
        ("tenant_id", "Tenant id (filled in by Register)", False, None), ("conversation", "Conversation id for scheduled posts (optional)", False, None), TUNNEL_FIELD]),
}  # fmt: skip


def collect(
    people: str,
    repos: list[dict],
    plat: str,
    fields: dict[str, str],
    port: str,
    codex: bool,
    retro: bool,
    twin: str = "",
    models: dict | None = None,
) -> dict:
    """The window's fields as the body `Api.save` takes: secret fields go to `secrets`, the rest to `chat`."""
    chat, secs = {"port": port}, {}
    for key, _label, secret, name in PLATFORMS[plat][2]:
        if secret and name:
            secs[name] = fields.get(key, "")
        elif secret:
            continue  # used once by a button (the Slack configuration token), never saved
        else:
            chat[key] = fields.get(key, "")
    answers = {"triggerers": people, "repos": [r for r in repos if r.get("path", "").strip()], "platform": plat, "chat": chat,
               "reviewer": "codex", "retro": retro, "twins": [twin.strip()] if twin.strip() else [], "models": models or {}}  # fmt: skip
    return {"answers": answers, "secrets": secs}


class Bridge:
    """What the window's page may call (pywebview exposes public methods only). Nothing here returns a secret, and nothing here raises:
    an exception reaches the page as {"ok": False, "error": ...}, never as a promise that fails with no message."""

    def __getattribute__(self, name):
        attr = object.__getattribute__(self, name)
        if name.startswith("_") or not callable(attr):
            return attr

        def safe(*a, **k):
            try:
                return attr(*a, **k)
            except Exception as exc:  # noqa: BLE001 - the page shows it; a silent failure is the bug this prevents
                return {"ok": False, "error": f"{type(exc).__name__}: {exc}"}

        return safe

    def __init__(self, api: Api):
        self._api, self._window, self._chat = api, None, None

    def platforms(self) -> dict:
        return {
            k: {"name": n, "help": h, "fields": [{"key": f[0], "label": f[1], "secret": f[2]} for f in fs]}
            for k, (n, h, fs) in PLATFORMS.items()
        }

    def status(self) -> dict:
        return self._api.status()

    def current(self) -> dict:
        return self._api.current()

    def jobs(self) -> dict:  # cheap: no machine checks, so the page can poll it
        return {k: {"running": j.running, "code": j.code, "lines": j.lines[-60:]} for k, j in self._api.jobs.items()}

    def login(self, who: str) -> dict:
        return self._api.login({"who": who})

    def send_code(self, text: str) -> dict:
        return self._api.job_input({"job": "claude", "text": text})

    def paste_token(self, token: str) -> dict:
        return self._api.paste_token({"token": token})

    def build_sandbox(self) -> dict:
        return self._api.build_sandbox()

    def slack_create(self, public_url: str, config_token: str) -> dict:
        return self._api.slack_create({"public_url": public_url, "config_token": config_token})  # the page opens install_url

    def teams_register(self, public_url: str, group: str) -> dict:
        return self._api.teams_register({"public_url": public_url, "group": group})

    def save(self, b: dict) -> dict:
        body = collect(b.get("people", ""), b.get("repos", []), b.get("platform", "gchat"), b.get("fields", {}), b.get("port", "8080"),
                       bool(b.get("codex")), bool(b.get("retro")), str(b.get("twin", "")), dict(b.get("models") or {}))  # fmt: skip
        return self._api.save(body)

    def team_invite(self, email: str, trigger: bool) -> dict:
        return self._api.team_invite({"email": email, "trigger": trigger})

    def join_team(self, url: str, code: str) -> dict:
        r = self._api.join_team({"url": url, "code": code})
        if r.get("ok"):
            self._open_chat()
            if self._chat is not None and self._window:
                self._window.hide()
        return r

    def start(self) -> dict:
        if (
            not self._api.cfg_path.exists() and self._api.local_chat() is not None
        ):  # joined a team: the hub answers, nothing runs here
            self._open_chat()
            if self._chat is not None and self._window:
                self._window.hide()
            return {"ok": True}
        r = self._api.start()
        if r.get("ok"):
            self._open_chat()
            if self._chat is not None and self._window:  # the chat is the app now; setup stays one click away, as Settings
                self._window.hide()
        return r

    def settings(self) -> dict:
        if self._window:
            self._window.show()
        return {"ok": True}

    def _closing_settings(self) -> bool:
        """Closing setup while the chat is open only hides it: Kiln keeps running, and Settings in the chat brings it back."""
        if self._chat is not None and self._window:
            self._window.hide()
            return False
        return True

    def open_chat(self) -> dict:
        if self._api.local_chat() is None:
            return {"ok": False, "error": "Chat here is for This computer or a Kiln team; your chat is in your chat app."}
        self._open_chat()
        return {"ok": True}

    def _open_chat(self, webview=None) -> None:
        """The chat, in a desktop window of its own, loaded from a string like this one. One window: a second call brings it to the front."""
        here = self._api.local_chat()
        if here is None:
            return
        if self._chat is not None:
            self._chat.show()
            return
        if webview is None:
            import webview
        try:
            projects = [{"name": n, "description": r.description} for n, r in config.load(self._api.cfg_path).registry().items()]
        except config.ConfigError:  # joined a team with no repositories of their own here
            projects = []
        self._chat = webview.create_window("Kiln", html=page("chat.html"), js_api=chatwin.ChatBridge(self, *here, projects=projects), width=1080, height=780,
                                           min_size=(560, 420), background_color="#0B191B", text_select=True)  # fmt: skip
        self._chat.events.closed += self._chat_closed

    def _chat_closed(self) -> None:
        """Closing the chat quits Kiln, setup window included: the chat is the app."""
        self._chat = None
        if self._window:
            self._window.destroy()

    def stop(self) -> dict:
        return self._api.stop()

    def update_check(self) -> dict:
        return self._api.update_check()

    def update(self) -> dict:
        r = self._api.update()
        if r.get("closing"):  # Windows: the install waits for this process, which ends once every window is closed
            for w in (self._chat, self._window):
                if w:
                    w.destroy()
        return r

    def relaunch(self) -> dict:
        return self._api.relaunch()

    def pick_folder(self) -> str | None:
        import webview

        got = self._window.create_file_dialog(webview.FileDialog.FOLDER) if self._window else None
        return got[0] if got else None


def page(name: str = "index.html") -> str:
    """The page with its fonts inlined: a page loaded from a string can read no files, and nothing is fetched from the network."""
    from base64 import b64encode
    from importlib import resources

    ui = resources.files("kiln") / "setup_ui"
    faces = "".join(
        f'@font-face{{font-family:"{fam}";src:url(data:font/woff2;base64,{b64encode((ui / "fonts" / f).read_bytes()).decode()}) format("woff2");'
        f"font-weight:{w};font-display:block}}"
        for fam, f, w in (
            ("Geist", "geist-latin.woff2", "100 900"),
            ("Geist Mono", "geist-mono-latin.woff2", "100 900"),
            ("Silkscreen", "silkscreen-400-latin.woff2", "400"),
        )  # fmt: skip
    )
    return (ui / name).read_text().replace("/*FONTS*/", faces)


def run(cfg_path: str) -> int:
    try:
        import webview
    except ImportError:
        print("kiln setup needs pywebview: pip install pywebview")
        return 1
    api = Api(cfg_path)
    bridge = Bridge(api)
    # Set up with This computer, Kiln is the chat app: it starts Kiln and opens the chat, and setup waits hidden as Settings.
    # After an update it starts again if it was running.
    chat_first = api.local_chat() is not None
    again = os.environ.pop(START_ENV, "") or chat_first
    bridge._window = webview.create_window("Kiln settings" if chat_first else "Kiln setup", html=page(), js_api=bridge, width=1180,
                                           height=800, min_size=(960, 660), background_color="#0B191B", hidden=chat_first)  # fmt: skip
    bridge._window.events.closing += bridge._closing_settings
    try:
        webview.start(bridge.start if again else None, private_mode=True)  # http_server stays off: html= is loaded from a string
    finally:
        api.stop()
    return 0
