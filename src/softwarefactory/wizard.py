"""`factory init`: ask what the install needs, check what the machine has, write factory.toml. Nothing is installed or changed beyond that file
(and the sandbox image, only if you say yes). Questions go through `ask`, so the whole flow is testable."""

from __future__ import annotations

import getpass
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path

from . import signin
from .sandbox import runner


def _q(s: str) -> str:
    return json.dumps(s)  # a JSON string is a valid TOML basic string


def render(a: dict) -> str:
    """factory.toml from the answers. Pure, so the exact file is tested."""
    out = [
        "# Written by `factory init`. Operator settings: nothing here can be changed by an agent or a chat message (SAFETY.md rule 6).",
        f"triggerers = {json.dumps(a['triggerers'])}  # Google Chat emails allowed to start work; empty means nobody",
        "max_rework_rounds = 3",
        f"reviewer_agent = {_q(a['reviewer'])}  # a different model family than the implementer reviews",
    ]
    if a.get("reviewer_model"):
        out.append(f"reviewer_model = {_q(a['reviewer_model'])}")
    for r in a["repos"]:
        out += ["", f"[repos.{r['name']}]", f"path = {_q(r['path'])}", f"description = {_q(r['description'])}"]
        if r.get("test_command"):
            out.append(f"test_command = {json.dumps(r['test_command'].split())}")
    out += [
        "",
        "[gchat]",
        f"audience = {_q(a['audience'])}  # the Google Cloud project number of the Chat app",
        f"port = {a['port']}",
    ]
    if a.get("space"):
        out += [
            f"ops_space = {_q(a['space'])}",
            "[gchat.webhooks]",
            f"{a['space']} = {_q(a['webhook_env'])}  # the variable that holds the space's webhook URL",
        ]
    if a.get("retro"):
        first = a["repos"][0]["name"]
        out += ["", "[[schedule]]", 'name = "retro"', "every_hours = 168", f"repo = {_q(first)}",
                'request = "Run the weekly retro: propose .factory/conventions.md changes for patterns that appeared at least twice."']  # fmt: skip
    return "\n".join(out) + "\n"


def checks(env=None, which=shutil.which, execute=subprocess.run) -> list[tuple[bool, str]]:
    env = os.environ if env is None else env
    gh = which("gh") and execute(["gh", "auth", "status"], capture_output=True, text=True, check=False).returncode == 0
    try:
        engine_ok, engine = runner.check(execute=execute, which=which, env=env)
    except Exception as exc:  # noqa: BLE001 - a missing engine is a finding, not a crash
        engine_ok, engine = False, str(exc)
    claude = runner.reviewer_auth("claude", env)
    return [
        (bool(which("git")), "git"),
        (bool(gh), "gh, logged in (gh auth login)" if not gh else "gh is logged in"),
        (engine_ok, f"sandbox: {engine}"),
        (bool(claude), f"Claude sign-in: {claude or 'not yet (the wizard asks for it below)'}"),
    ]


def sign_in(ask, say, secret, state_dir: Path, reviewer: str, env, which, execute) -> None:
    """The two sign-ins, subscription only. Claude: paste the token `claude setup-token` prints (saved 0600 in the state dir, never in
    factory.toml). Codex: run its own `codex login` here, in this terminal, if it is installed and nobody is signed in."""
    signin.load(state_dir, env)
    if runner.reviewer_auth("claude", env):
        say("Claude: signed in (token found).")
    else:
        say("Claude: in another terminal run `claude setup-token` and sign in with your Claude account; it prints a token.")
        token = secret("Paste the token here (hidden, blank to do it later): ").strip()
        if token:
            say(f"  Saved to {signin.save(state_dir, token)} (mode 0600).")
    if reviewer != "codex" or runner.reviewer_auth("codex", env):
        return
    if not which("codex"):
        say("Codex: not installed. `npm install -g @openai/codex`, then `codex login`.")
    elif ask("Codex: sign in now with your ChatGPT account? (Y/n) [y]: ").strip().lower()[:1] != "n":
        execute(["codex", "login"], check=False)  # its own browser sign-in; this process only waits


def run(ask: Callable[[str], str] = input, say: Callable[[str], None] = print, out: str | Path = "factory.toml", env=None,
        which=shutil.which, execute=subprocess.run, build=runner.build, secret=getpass.getpass) -> int:  # fmt: skip
    env = os.environ if env is None else env
    out = Path(out)

    def q(prompt: str, default: str = "") -> str:
        got = ask(f"{prompt}{f' [{default}]' if default else ''}: ").strip()
        return got or default

    def yes(prompt: str, default: bool = False) -> bool:
        return (q(prompt + (" (Y/n)" if default else " (y/N)"), "y" if default else "n").lower()[:1]) == "y"

    say("Checking this machine:")
    found = checks(env, which, execute)
    for ok, what in found:
        say(f"  [{'ok' if ok else 'missing'}] {what}")
    if out.exists() and not yes(f"{out} exists. Overwrite it", False):
        say("Left it as it was.")
        return 1

    team = q("Just you, or a team? (solo/team)", "solo").lower().startswith("t")
    people = [
        x.strip()
        for x in q("Google Chat emails allowed to start work" + (", comma separated" if team else "")).split(",")
        if x.strip()
    ]
    repos = []
    while True:
        path = q("Path of the repository", "." if not repos else "")
        if not path:
            break
        name = q("Name for it", Path(path).resolve().name)
        repos.append({"path": path, "name": name, "description": q("One line on what it is (the factory uses it to pick the repo)"),
                      "test_command": q("Command that runs its tests (blank to skip)")})  # fmt: skip
        if not yes("Another repository", False):
            break
    if not (people and repos):
        say("Need at least one email and one repository.")
        return 1

    codex = runner.reviewer_auth("codex", env)
    say(
        f"Reviewer: Codex reviews with a different model than the one that builds ({'found ' + codex if codex else 'no Codex login found yet'})."
    )
    reviewer = "codex" if yes("Use Codex as the reviewer", True) else "claude"

    audience, port = q("Google Cloud project number of the Chat app"), int(q("Port to listen on", "8080"))
    space = q("Google Chat space id for scheduled and incident posts (blank to skip)")
    answers = {
        "triggerers": people, "repos": repos, "reviewer": reviewer, "audience": audience, "port": port, "space": space,
        "webhook_env": f"FACTORY_WEBHOOK_{space.upper()}", "retro": team and yes("Run a weekly retro that proposes folder conventions", True),
    }  # fmt: skip
    out.write_text(render(answers))
    say(f"Wrote {out}.")
    sign_in(ask, say, secret, out.parent / ".factory-state", reviewer, env, which, execute)
    if space:
        say(
            f"  Put the space's webhook URL in the environment: export {answers['webhook_env']}=<url>   (it is a secret; never in the file)"
        )
    if not found[2][0] and yes("Build the sandbox image now (needs OrbStack or Docker running)", False):
        build()
    say(f"Next: factory -c {out} doctor, then factory -c {out} serve. See INSTALL.md for the Chat app and exposing the endpoint.")
    return 0
