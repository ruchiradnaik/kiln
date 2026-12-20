# Install

**Sign-in is by subscription only: Kiln never uses an API key.** Claude and Codex sign in through their own browser logins, on the
machine that runs Kiln. One Claude sign-in and one Codex sign-in belong to that install, and everyone in `triggerers` shares them
(their own accounts are never touched). Check your plan's terms allow a shared service before you rely on this.

Kiln is a Python package you run yourself, for one developer or a whole team. It keeps your code on your machines: agents are your own
Claude Code and Codex, run on this machine in a git worktree per task, and the only services it talks to are your git host, your chat platform (Google Chat, Slack or Microsoft Teams), and the model APIs.

**Status (v1.0.0):** run live end to end on macOS with OrbStack and Google Chat: a question answered in chat, a build request taken
from chat to a draft PR, and a log incident fixed through a Codex review to a draft PR. Slack and Teams pass their tests but have not
been run live yet. Windows (1.0.1) and Linux are installed and tested on every commit in CI; the Linux setup window needs GTK or Qt for pywebview.

## 1. What you need

| Need | Check |
|---|---|
| git | `git --version`. Python 3.13 comes with the install (uv fetches it); so does pywebview, which draws the setup window |
| GitHub access for pushing and opening PRs | `gh auth login` once |
| Claude Code installed | `npm install -g @anthropic-ai/claude-code`. The wizard installs the Kiln skills into it (the `kiln@kiln` plugin) |
| Codex installed | `npm install -g @openai/codex`. Required: Codex reviews every change |
| OrbStack, Docker Desktop or Docker (optional) | only for `agent_runtime = "sandbox"`, which runs agents in a network-isolated container |
| A chat platform (optional) | Google Chat, Slack or Microsoft Teams, and rights to create an app there. Without one, the Kiln app is the chat |

## 2. Install and open the setup wizard

```bash
curl -fsSL https://kiln.ruchiradnaik.dev/install.sh | sh
```

On Windows 10 or 11, in PowerShell ([read it first](docs/install.ps1)):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://kiln.ruchiradnaik.dev/install.ps1 | iex"
```

It does the same with no administrator rights and adds Kiln to the Start menu. With `agent_runtime = "sandbox"`, agents run in Docker Desktop (WSL 2 backend); the
setup wizard checks for it. If the Claude sign-in button cannot capture the token on Windows, use *Paste a token instead*.

The script ([read it first](docs/install.sh); it is short) installs [uv](https://docs.astral.sh/uv/) if you have no uv, installs the
`kiln` command as an isolated Python 3.13 tool from this release's tag on GitHub, adds a Kiln app (macOS: `~/Applications/Kiln.app`;
Linux: a desktop entry), and opens the setup wizard. It needs no sudo, and running it again upgrades. Settings: `KILN_REF=<tag>` installs
another release, `KILN_NO_APP=1` skips the app, `KILN_NO_SETUP=1` skips opening the wizard.

Without the script:

```bash
uv tool install --python 3.13 "git+https://github.com/ruchiradnaik/kiln@v1.0.0"
kiln setup
```

Your settings go to `~/.kiln/kiln.toml` (or `kiln.toml` in the folder you run `kiln` from, if there is one), and Kiln's state (tasks,
audit log, worktrees, saved sign-ins) to `.kiln-state/` next to it.

`kiln setup` opens the setup wizard, a desktop window on this machine (pywebview: the system's own web view inside a native window, with
no server, no open port and nothing loaded from the network). Everything else happens there; you type nothing more in a
terminal, and no credential is typed into a browser page of ours:

1. **This machine:** git, GitHub, Claude Code and its sign-in. It installs the Kiln skills into your Claude Code
   (`claude plugin marketplace add ruchiradnaik/kiln`, `claude plugin install kiln@kiln`); the output is in console.log.
2. **Sign in:** *Sign in with Claude* and *Sign in with ChatGPT* open each product's own browser login. Kiln captures the
   result and saves it on this machine in `.kiln-state/sign-in.env` (mode 0600, ignored by git). Nobody copies a token. Your Claude Code's own login works too;
   the saved token is what the sandbox runtime needs, since a container cannot read your Mac's keychain. If the sign-in does not
   work, the window has a masked paste box as a fallback.
3. **People and repositories:** who may start work, which repos Kiln knows, a log file per repo to watch (self-healing), your twin, a
   weekly retro, and the models: `build` (the session that does the task), `chat` and `review` (Codex). Empty uses the CLI's default.
4. **Chat:** pick This computer (no chat app: the Kiln app is the chat; after setup, opening Kiln opens the chat, and *Settings* in it brings these screens back), Google Chat, Slack or Teams. The window shows the steps for that platform next to the fields; secret fields are masked. Secrets (webhook URL, signing
   secret, bot token, app password) go to the same 0600 file, never into `kiln.toml`.
5. **Save and start:** Save stays disabled while anything required is missing, and lists what. It writes `kiln.toml` (an existing file
   is kept as `kiln.toml.bak`, and settings the window does not show are kept) and starts Kiln. Closing the window stops Kiln; to keep it running
   use the service manager below.

The wizard runs no web server and opens no port. Everything it writes is also a plain key you can edit:
see [kiln.example.toml](kiln.example.toml).

## 3. The chat app (the steps the page shows)

Kiln listens on `127.0.0.1:<port>` only. Your chat platform must reach it over HTTPS: put a reverse proxy or a tunnel in front
(Cloudflare Tunnel, ngrok, Caddy, nginx). Set `host = "0.0.0.0"` in the chat table only if the proxy is on another machine.

**Stable URL (recommended):** a quick tunnel (`cloudflared tunnel --url ...`) gets a new hostname on every restart and silently breaks the chat app. Instead create a named tunnel in Cloudflare Zero Trust (Networks > Tunnels), add a public hostname pointing to `http://localhost:<port>`, and paste its token in the setup window (or set `FACTORY_TUNNEL_TOKEN`). `kiln serve` then keeps `cloudflared` running and restarts it if it drops. Needs `cloudflared` installed.

| | Endpoint | What you create | Secrets |
|---|---|---|---|
| Google Chat | `https://<host>/chat` | A Chat app (HTTP endpoint) in a Google Cloud project; its project **number** is `audience`; an incoming webhook in the space | the webhook URL |
| Slack | `https://<host>/slack/events` | A Slack app with scopes `app_mentions:read`, `chat:write`, `users:read`, `users:read.email`, `im:history`; subscribe to `app_mention` and `message.im` | signing secret, bot token |
| Teams | `https://<host>/api/messages` | An Azure Bot (single tenant) with the Teams channel, uploaded to your team | the bot's client secret (app id and tenant id go in the config) |

Shortcuts to know: Google Chat takes one webhook per space and a thread reply must @mention `@kiln`; Slack identifies people by the
email Slack has for them; Teams identifies people by Entra object id (not email), so `triggerers` holds object ids on Teams.

## 4. Run it

In the chat, talk to `@kiln` in plain words: it is your Claude Code in your repo, in a worktree of its own per conversation. Ask
it anything, ask it to change code, and ask it to open a PR when the change is ready. Each conversation (a thread, or the space's main
chat) keeps one worktree, named after the request (`.kiln-state/wt/<repo>/fix-cart-shipping-3f9a`), and resumes one Claude Code
session, so later replies are quick. A PR or a hard stop ends it; `@kiln new: ...` starts over; a day of quiet starts a fresh
session in the same worktree. When you ask for a PR, Kiln runs the gate, the checks and a blind
review first, and posts the draft PR with its merge brief. `@kiln build <request>` still runs the full pipeline (triage, plan, build,
review). **You merge the PR; Kiln never does.**

To keep it running without the page, use your service manager. Secrets are loaded from `.kiln-state/sign-in.env` automatically. A minimal systemd unit:

```ini
[Service]
ExecStart=%h/.local/bin/kiln -c %h/.kiln/kiln.toml serve
Restart=on-failure
```

On macOS use a launchd agent with the same command. `kiln doctor` checks the repo, Claude Code (or the sandbox) and both sign-ins.

## 5. Solo or team

- **Solo:** one person in `triggerers`. The reviewer is your second pair of eyes. A twin is optional (`@kiln twin on`): it talks your request
  through before building.
- **Team:** list every person who may start work in `triggerers`. Each developer decides for themselves whether to have a twin
  (`@kiln twin on` / `off`; never on by default). Add a `CODEOWNERS` file so twins know who owns what. Several repos go in
  `[repos.<name>]`: a request names one, or Kiln asks.
- **A team with no chat app: the Kiln hub.** One machine runs the hub, and everyone chats in their own Kiln app. On the hub, pick
  *Team hub* in the setup window's *Chat platform* step (the hub's https address, your GitHub login, an optional tunnel token), save,
  and make each person's code under *Invite someone*. Or by hand, in `kiln.toml`:

  ```toml
  chat_platform = "kiln"
  triggerers = ["your-github-login"]

  [kiln]
  user = "your-github-login"   # the hub's operator
  port = 8090                  # the chat API listens on 127.0.0.1 only
  # db_url = "postgresql://..." # optional; else <state_dir>/chat.db (SQLite)
  ```

  Give it an HTTPS address teammates can reach: a Cloudflare tunnel (`FACTORY_TUNNEL_TOKEN`, hostname -> `http://localhost:8090`) or an
  HTTPS proxy. The hub refuses plain HTTP from anywhere but its own machine. Then, on the hub:

  ```bash
  kiln team invite ana@example.com            # prints a one-time code, valid 24 hours
  kiln team invite ben@example.com --trigger  # Ben may also start work
  kiln team remove ben                        # his token stops working at once
  ```

  Ana signs GitHub in on her machine (`gh auth login`), opens the Kiln app, and under *Machine check* opens *Join a team*: the hub's
  address and the code. Her token is saved in her secrets file (0600); her login is her GitHub login, read from her own `gh`. In the chat
  window, *+ new group* makes a group (a project: its repositories, people and threads) with you as owner. A group's *people* panel adds
  someone who joined, invites someone new, and, only when you press *Invite to repositories*, asks GitHub to invite them with push access
  (the operator must be an admin of the repo; otherwise it says *Needs an admin* with the link). Removing someone keeps their repository
  access unless you tick *Remove from repositories*, and then only for what Kiln invited them to.

## 6. When something is wrong

| Symptom | Look at |
|---|---|
| The page says not signed in | press the sign-in button again; a Codex login that is months old needs doing again |
| A task escalates with "the implement session failed" or the agent errors | `kiln diagnose <task>`; with the sandbox, `~/.kiln/sandbox/blocked.log` lists any host the proxy refused |
| Kiln stopped while a task was running | nothing: at start-up it continues the task in its own session and worktree, or hands it to a person |
| Chat messages never arrive | the app's endpoint URL, then Kiln's stderr; a 401 means the audience, signing secret or app id does not match |
| Nothing posts back | the webhook (Google Chat) or bot token (Slack) or client secret (Teams), and that the app is in the space or team |

## 6b. The desktop app

Each release has a desktop app built from `desktop/` (Tauri): `Kiln-macos-arm64.app.tar.gz`, `Kiln-macos-x64.app.tar.gz`,
`Kiln-windows-x64-setup.exe` and `Kiln-linux-x64.AppImage`. The installers put it in `~/Applications/Kiln.app`, the Start menu or
`~/.local/share/kiln/`. It is unsigned: installed by the one-line command it opens normally; a copy downloaded with a browser may need
right-click, Open (macOS) or *More info, Run anyway* (Windows). The app starts the engine (`kiln app-bridge`) itself; its log is
`~/.kiln/app.log`. To build it yourself: `cd desktop && npm ci && npx tauri build` (Rust and Python with Kiln installed).

## 7. Upgrade and remove

Upgrade: when a new release is out, the setup window shows *Update to vX.Y.Z* at the top right and Kiln says so once in chat
(the This computer chat gets an *Update now* button; other chats hear it the next time they talk to Kiln). Press it: Kiln installs the release and reopens (and starts again if it was running). Or run `kiln update`,
or the install command again. Refresh the Kiln skills with `claude plugin marketplace update kiln`. With the sandbox runtime, press *Build sandbox image* again. The check only asks GitHub for the latest release tag.

Remove: `uv tool uninstall kiln`, delete `~/Applications/Kiln.app` (macOS) or `~/.local/share/applications/kiln.desktop` (Linux),
delete `~/.kiln/` (settings, state, saved sign-ins), and remove the chat app from your workspace.

## Upgrading from the software factory (before v1)

The `factory` command still works and is the same program. An existing `factory.toml` is read when there is no `kiln.toml`, an existing
`.factory-state/` is used when there is no `.kiln-state/`, `.factory/conventions.md` is read when a folder has no `.kiln/` one, and
`@factory` still reaches Kiln in chat. New task branches are named `kiln/<task>`. Environment variables keep their `FACTORY_` names.
