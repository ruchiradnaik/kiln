"""What the setup UI needs from the machine and the config: `checks` (what is installed and signed in) and `render` (the factory.toml text for
a set of answers). The questions themselves are asked in the desktop wizard window (desktop.py); there is no terminal Q&A and no browser page."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess

from .sandbox import runner


def _q(s: str) -> str:
    return json.dumps(s)  # a JSON string is a valid TOML basic string


def webhook_env(space: str) -> str:
    return "FACTORY_WEBHOOK_" + re.sub(r"\W", "_", space).upper()


def render(a: dict) -> str:
    """factory.toml from the answers. Pure, so the exact file is tested. Secrets are never in it (they go to the 0600 secrets file)."""
    plat = a.get("platform", "gchat")
    out = [
        "# Written by the factory setup UI. Operator settings: nothing here can be changed by an agent or a chat message (SAFETY.md rule 6).",
        f"triggerers = {json.dumps(a['triggerers'])}  # who may start work (chat email; Teams: Entra object id); empty means nobody",
        "max_rework_rounds = 3",
        f"reviewer_agent = {_q(a['reviewer'])}  # a different model family than the implementer reviews",
        f"chat_platform = {_q(plat)}",
    ]
    if a.get("twins"):
        out.append(
            f"twins = {json.dumps(a['twins'])}  # each person's own consent, given at setup: their twin is always on (`twin pause` stops it)"
        )
    if a.get("reviewer_model"):
        out.append(f"reviewer_model = {_q(a['reviewer_model'])}")
    for r in a["repos"]:
        out += ["", f"[repos.{r['name']}]", f"path = {_q(r['path'])}", f"description = {_q(r['description'])}"]
        if r.get("test_command"):
            out.append(f"test_command = {json.dumps(r['test_command'].split())}")
    c = a.get("chat", {})
    out += ["", f"[{plat}]", f"port = {int(c.get('port') or 8080)}"]
    if c.get("public_url"):
        out.append(f"public_url = {_q(c['public_url'].rstrip('/'))}  # the hub's own https endpoint; chat platforms call it")
    if plat == "gchat":
        out.append(f"audience = {_q(str(c.get('audience', '')))}  # the Google Cloud project number of the Chat app")
        if c.get("space"):
            out += [
                f"ops_space = {_q(c['space'])}",
                "[gchat.webhooks]",
                f"{c['space']} = {_q(webhook_env(c['space']))}  # the variable that holds the space's webhook URL",
            ]
    elif plat == "slack":
        if c.get("channel"):
            out.append(f"ops_channel = {_q(c['channel'])}")
    elif plat == "teams":
        out += [f"app_id = {_q(c.get('app_id', ''))}", f"tenant_id = {_q(c.get('tenant_id', ''))}"]
        if c.get("conversation"):
            out.append(f"ops_conversation = {_q(c['conversation'])}")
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
        (bool(claude), f"Claude sign-in: {claude or 'not yet'}"),
    ]
