"""What the setup UI needs from the machine and the config: `checks` (what is installed and signed in) and `render` (Kiln.toml text for
a set of answers). The questions themselves are asked in the desktop wizard window (desktop.py); there is no terminal Q&A and no browser page."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess

from .sandbox import runner


def _q(s: str) -> str:
    return json.dumps(s)  # a JSON string is a valid TOML basic string


def webhook_env(space: str) -> str:
    return "FACTORY_WEBHOOK_" + re.sub(r"\W", "_", space).upper()


# What the window writes. Everything else in an existing file (hand-written settings, [[logs]] extras, [incidents], schedules) is kept.
MANAGED_TOP = {
    "models",
    "triggerers",
    "max_rework_rounds",
    "reviewer_agent",
    "chat_platform",
    "twins",
    "repos",
    "logs",
    "schedule",
}
MANAGED_REPO = {"path", "description", "test_command"}
MANAGED_CHAT = {
    "gchat": {"port", "public_url", "audience", "ops_space", "webhooks"},
    "slack": {"port", "public_url", "ops_channel"},
    "teams": {"port", "public_url", "app_id", "tenant_id", "ops_conversation"},
    "local": {"port"},
    "kiln": {"port", "public_url", "user"},
}
BARE = re.compile(r"^[A-Za-z0-9_-]+$")


def _key(k: str) -> str:
    return k if BARE.match(k) else _q(k)


def _val(v) -> str:
    """A TOML value. Only the shapes tomllib gives back from a config file: scalars, lists, inline tables."""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int | float):
        return repr(v)
    if isinstance(v, str):
        return _q(v)
    if isinstance(v, list):
        return "[" + ", ".join(_val(x) for x in v) + "]"
    if isinstance(v, dict):
        return "{" + ", ".join(f"{_key(k)} = {_val(x)}" for k, x in v.items()) + "}"
    raise TypeError(f"cannot write {type(v).__name__} to TOML")


def _keys(d: dict, skip=()) -> list[str]:
    """The plain keys of a table (sub-tables are written as their own tables)."""
    return [f"{_key(k)} = {_val(v)}" for k, v in d.items() if k not in skip and not isinstance(v, dict)]


def _table(name: str, d: dict) -> list[str]:
    out = ["", f"[{name}]", *_keys(d)]
    for k, v in d.items():
        if isinstance(v, dict):
            out += _table(f"{name}.{_key(k)}", v)
    return out


def render(a: dict, keep: dict | None = None) -> str:
    """kiln.toml from the answers, merged over `keep` (the existing file, parsed): what the window manages comes from the answers,
    everything else from `keep`. Pure, so the exact file is tested. Secrets are never in it (they go to the 0600 secrets file)."""
    keep = keep or {}
    plat = a.get("platform", "gchat")
    out = [
        "# Written by the kiln setup UI. Operator settings: nothing here can be changed by an agent or a chat message (SAFETY.md rule 6).",
        f"triggerers = {json.dumps(a['triggerers'])}  # who may start work (chat email; Teams: Entra object id); empty means nobody",
        f"max_rework_rounds = {int(keep.get('max_rework_rounds', 3))}",
        'reviewer_agent = "codex"  # Codex reviews: a different model family than Claude, which builds',
        f"chat_platform = {_q(plat)}",
    ]
    if a.get("twins"):
        out.append(
            f"twins = {json.dumps(a['twins'])}  # each person's own consent, given at setup: their twin is always on (`twin pause` stops it)"
        )
    if a.get("reviewer_model"):
        out.append(f"reviewer_model = {_q(a['reviewer_model'])}")
    tables = {k: v for k, v in keep.items() if k not in MANAGED_TOP and k not in MANAGED_CHAT and isinstance(v, dict)}
    out += _keys(
        {
            k: v
            for k, v in keep.items()
            if k not in MANAGED_TOP and not (k == "reviewer_model" and a.get("reviewer_model")) and not _is_tables(v)
        }
    )
    if models := {
        k: str(v).strip() for k, v in (a.get("models") or {}).items() if k in ("build", "chat", "review") and str(v).strip()
    }:
        out += ["", "[models]  # which model does which work; a missing one is the CLI's own default",
                *(f"{k} = {_q(v)}" for k, v in models.items())]  # fmt: skip
    old_repos = keep.get("repos", {})
    for r in a["repos"]:
        out += ["", f"[repos.{_key(r['name'])}]", f"path = {_q(r['path'])}", f"description = {_q(r['description'])}"]
        if r.get("test_command"):
            out.append(f"test_command = {json.dumps(shlex.split(r['test_command']))}")
        out += _keys(old_repos.get(r["name"], {}), MANAGED_REPO)
    c = a.get("chat", {})
    old_chat = keep.get(plat, {})
    out += ["", f"[{plat}]", f"port = {int(c.get('port') or 8080)}"]
    if c.get("public_url"):
        out.append(f"public_url = {_q(c['public_url'].rstrip('/'))}  # the hub's own https endpoint; chat platforms call it")
    if plat == "gchat":
        out.append(f"audience = {_q(str(c.get('audience', '')))}  # the Google Cloud project number of the Chat app")
        hooks = dict(old_chat.get("webhooks", {}))
        if c.get("space"):
            out.append(f"ops_space = {_q(c['space'])}")
            hooks[c["space"]] = webhook_env(c["space"])
    elif plat == "slack":
        if c.get("channel"):
            out.append(f"ops_channel = {_q(c['channel'])}")
    elif plat == "kiln":
        out.append(f"user = {_q(str(c.get('user', '')).strip())}  # the hub's operator: their GitHub login")
    elif plat == "teams":
        out += [f"app_id = {_q(c.get('app_id', ''))}", f"tenant_id = {_q(c.get('tenant_id', ''))}"]
        if c.get("conversation"):
            out.append(f"ops_conversation = {_q(c['conversation'])}")
    out += _keys(old_chat, MANAGED_CHAT.get(plat, set()))
    if plat == "gchat" and hooks:
        out += [
            "[gchat.webhooks]",
            *(f"{_key(s)} = {_q(v)}  # the variable that holds the space's webhook URL" for s, v in hooks.items()),
        ]
    for k, v in old_chat.items():
        if isinstance(v, dict) and k not in MANAGED_CHAT.get(plat, set()):
            out += _table(f"{plat}.{_key(k)}", v)
    for other, v in keep.items():  # another platform's table, from before a switch: harmless, and kept for switching back
        if other in MANAGED_CHAT and other != plat and isinstance(v, dict):
            out += _table(other, v)
    for name, v in tables.items():
        out += _table(_key(name), v)
    out += _logs(a["repos"], keep.get("logs", []))
    for s in keep.get("schedule", []):
        if s.get("name") != "retro":
            out += ["", "[[schedule]]", *_keys(s)]
    if a.get("retro"):
        first = a["repos"][0]["name"]
        out += ["", "[[schedule]]", 'name = "retro"', "every_hours = 168", f"repo = {_q(first)}",
                'request = "Run the weekly retro: propose .kiln/conventions.md changes for patterns that appeared at least twice."']  # fmt: skip
    for k, v in keep.items():  # any other array of tables, as it was
        if k not in MANAGED_TOP and _is_tables(v):
            for item in v:
                out += ["", f"[[{_key(k)}]]", *_keys(item)]
    return "\n".join(out) + "\n"


def _is_tables(v) -> bool:
    return isinstance(v, list) and bool(v) and all(isinstance(x, dict) for x in v)


def _logs(repos: list[dict], old: list[dict]) -> list[str]:
    """The window shows one log per repo: the first one the file had for it. That one is replaced by the window's value (its threshold and
    other settings carried over); any further logs of a repo that is still there are kept; logs of a removed repo go with it."""
    names, out, shown = {r["name"] for r in repos}, [], set()
    by_repo = {r["name"]: (r.get("log") or "").strip() for r in repos}
    for x in old:
        repo = x.get("repo", "")
        if repo not in names:
            continue
        if repo not in shown:
            shown.add(repo)
            if by_repo[repo]:
                out.append({**x, "path": by_repo[repo]})
            continue
        out.append(x)
    out += [{"path": p, "repo": n} for n, p in by_repo.items() if p and n not in shown]
    return [line for x in out for line in ("", "[[logs]]", *_keys(x))]


def current(keep: dict) -> dict:
    """The window's fields from an existing config (parsed), so opening the window shows what is set. Secrets are never read back."""
    plat = keep.get("chat_platform", "gchat" if keep else "local")  # a first install starts on the chat that needs no app
    c = keep.get(plat, {})
    first_log = {}
    for x in keep.get("logs", []):
        first_log.setdefault(x.get("repo", ""), x.get("path", ""))
    fields = {k: str(c[k]) for k in ("public_url", "audience", "app_id", "tenant_id", "user") if c.get(k)}
    for key, cfg_key in (("space", "ops_space"), ("channel", "ops_channel"), ("conversation", "ops_conversation")):
        if c.get(cfg_key):
            fields[key] = str(c[cfg_key])
    return {
        "people": ", ".join(keep.get("triggerers", [])),
        "repos": [
            {
                "path": r.get("path", ""),
                "name": n,
                "description": r.get("description", ""),
                "test_command": shlex.join(r.get("test_command", [])),
                "log": first_log.get(n, ""),
            }  # fmt: skip
            for n, r in keep.get("repos", {}).items()
        ],
        "platform": plat,
        "fields": fields,
        "port": str(c.get("port", 8080)),
        "reviewer": "codex",
        "models": dict(keep.get("models", {})),
        "twin": (keep.get("twins") or [""])[0],
        "retro": any(s.get("name") == "retro" for s in keep.get("schedule", [])),
    }


def checks(env=None, which=shutil.which, execute=subprocess.run, runtime: str = "host") -> list[tuple[bool, str]]:
    """`runtime` host checks for Claude Code on this machine and its own login; sandbox for the container and the token."""
    from . import hostagent

    env = os.environ if env is None else env
    gh = which("gh") and execute(["gh", "auth", "status"], capture_output=True, text=True, check=False).returncode == 0
    try:
        if runtime == "host":
            engine_ok, engine = hostagent.check(env, execute, which)
        else:
            engine_ok, engine = runner.check(execute=execute, which=which, env=env)
    except Exception as exc:  # noqa: BLE001 - a missing engine is a finding, not a crash
        engine_ok, engine = False, str(exc)
    claude = hostagent.signed_in(env, execute, which) if runtime == "host" else runner.reviewer_auth("claude", env)
    out = [
        (bool(which("git")), "git"),
        (bool(gh), "gh, logged in (gh auth login)" if not gh else "gh is logged in"),
        (engine_ok, f"{'agents' if runtime == 'host' else 'sandbox'}: {engine}"),
        (bool(claude), f"Claude sign-in: {claude or 'not yet'}"),
    ]
    if runtime == "host":
        have = engine_ok and hostagent.skills_installed(execute)
        out.append(
            (
                have,
                f"skills: {'the kiln plugin is installed in Claude Code' if have else 'installing the kiln plugin (claude plugin install kiln@kiln)'}",
            )
        )
    return out
