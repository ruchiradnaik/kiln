# Install

**Sign-in is by subscription only: the factory never uses an API key.** Claude and Codex sign in through their own browser logins, on the
machine that runs the factory. One Claude sign-in and one Codex sign-in belong to that install, and everyone in `triggerers` shares them
(their own accounts are never touched). Check your plan's terms allow a shared service before you rely on this.

The factory is a Python package you run yourself, for one developer or a whole team. It keeps your code on your machines: agents run in a
local Docker sandbox, and the only services it talks to are your git host, your chat platform (Google Chat, Slack or Microsoft Teams), and the model APIs.

**Status:** nothing here has been run end to end against a live chat app, Codex or OrbStack yet. The steps follow each product's docs;
where a step is a guess it says so. If one fails, the setup wizard and `factory doctor` say what.

## 1. What you need

| Need | Check |
|---|---|
| Python 3.13+ and git | `python3 --version`, `git --version`. `pip install` also brings pywebview, which draws the setup window |
| GitHub access for pushing and opening PRs | `gh auth login` once |
| OrbStack (macOS) or Docker, running | the setup wizard checks it and builds the sandbox image for you |
| Claude Code installed | `npm install -g @anthropic-ai/claude-code` |
| Codex installed (recommended: a second model reviews) | `npm install -g @openai/codex`. No Codex? Claude reviews instead |
| A chat platform | Google Chat, Slack or Microsoft Teams, and rights to create an app there |

## 2. Install and open the setup wizard

```bash
pip install "git+https://github.com/ruchiradnaik/self-maintaining-apis#subdirectory=factory"
factory setup
```

`factory setup` opens the setup wizard, a desktop window on this machine (pywebview: the system's own web view inside a native window, with
no server, no open port and nothing loaded from the network). Everything else happens there; you type nothing more in a
terminal, and no credential is typed into a browser page of ours:

1. **This machine:** git, GitHub, sandbox. One button builds the sandbox image.
2. **Sign in:** *Sign in with Claude* and *Sign in with ChatGPT* open each product's own browser login. The factory captures the
   result and saves it on this machine in `.factory-state/sign-in.env` (mode 0600, ignored by git). Nobody copies a token. Why a saved login
   at all: agents run in a container, which cannot read your Mac's keychain, so the login has to be handed in. If the sign-in does not
   work, the window has a masked paste box as a fallback.
3. **People and repositories:** who may start work, which repos the factory knows, whether Codex reviews, a weekly retro.
4. **Chat:** pick Google Chat, Slack or Teams. The window shows the steps for that platform next to the fields; secret fields are masked. Secrets (webhook URL, signing
   secret, bot token, app password) go to the same 0600 file, never into `factory.toml`.
5. **Save and start:** writes `factory.toml` and starts the factory. Closing the window stops the factory; to keep it running
   use the service manager below.

The wizard runs no web server and opens no port. Everything it writes is also a plain key you can edit:
see [factory.example.toml](factory.example.toml).

## 3. The chat app (the steps the page shows)

The factory listens on `127.0.0.1:<port>` only. Your chat platform must reach it over HTTPS: put a reverse proxy or a tunnel in front
(Cloudflare Tunnel, ngrok, Caddy, nginx). Set `host = "0.0.0.0"` in the chat table only if the proxy is on another machine.

**Stable URL (recommended):** a quick tunnel (`cloudflared tunnel --url ...`) gets a new hostname on every restart and silently breaks the chat app. Instead create a named tunnel in Cloudflare Zero Trust (Networks > Tunnels), add a public hostname pointing to `http://localhost:<port>`, and paste its token in the setup window (or set `FACTORY_TUNNEL_TOKEN`). `factory serve` then keeps `cloudflared` running and restarts it if it drops. Needs `cloudflared` installed.

| | Endpoint | What you create | Secrets |
|---|---|---|---|
| Google Chat | `https://<host>/chat` | A Chat app (HTTP endpoint) in a Google Cloud project; its project **number** is `audience`; an incoming webhook in the space | the webhook URL |
| Slack | `https://<host>/slack/events` | A Slack app with scopes `app_mentions:read`, `chat:write`, `users:read`, `users:read.email`, `im:history`; subscribe to `app_mention` and `message.im` | signing secret, bot token |
| Teams | `https://<host>/api/messages` | An Azure Bot (single tenant) with the Teams channel, uploaded to your team | the bot's client secret (app id and tenant id go in the config) |

Shortcuts to know: Google Chat takes one webhook per space and a thread reply must @mention `@factory`; Slack identifies people by the
email Slack has for them; Teams identifies people by Entra object id (not email), so `triggerers` holds object ids on Teams.

## 4. Run it

In the chat, talk to `@factory` in plain words: it is Claude Code in your repo (sandboxed, in a worktree of its own per conversation). Ask
it anything, ask it to change code, and ask it to open a PR when the change is ready. Each conversation (a thread, or the space's main
chat) keeps one worktree, named after the request (`.factory-state/wt/<repo>/fix-cart-shipping-3f9a`), and resumes one Claude Code
session, so later replies are quick. A PR or a hard stop ends it; `@factory new: ...` starts over; a day of quiet starts a fresh
session in the same worktree. When you ask for a PR, the factory runs the gate, the checks and a blind
review first, and posts the draft PR with its merge brief. `@factory build <request>` still runs the full pipeline (triage, plan, build,
review). **You merge the PR; the factory never does.**

To keep it running without the page, use your service manager. Secrets are loaded from `.factory-state/sign-in.env` automatically. A minimal systemd unit:

```ini
[Service]
WorkingDirectory=/srv/factory
ExecStart=/usr/local/bin/factory -c factory.toml serve
Restart=on-failure
```

On macOS use a launchd agent with the same command. `factory -c factory.toml doctor` checks the repo, sandbox and both sign-ins.

## 5. Solo or team

- **Solo:** one person in `triggerers`. The reviewer is your second pair of eyes. A twin is optional (`@factory twin on`): it talks your request
  through before building.
- **Team:** list every person who may start work in `triggerers`. Each developer decides for themselves whether to have a twin
  (`@factory twin on` / `off`; never on by default). Add a `CODEOWNERS` file so twins know who owns what. Several repos go in
  `[repos.<name>]`: a request names one, or the factory asks.

## 6. When something is wrong

| Symptom | Look at |
|---|---|
| The page says not signed in | press the sign-in button again; a Codex login that is months old needs doing again |
| A task escalates with "triage failed" or the agent errors | `factory diagnose <task>`; `~/.softwarefactory/sandbox/blocked.log` lists any host the proxy refused |
| Chat messages never arrive | the app's endpoint URL, then the factory's stderr; a 401 means the audience, signing secret or app id does not match |
| Nothing posts back | the webhook (Google Chat) or bot token (Slack) or client secret (Teams), and that the app is in the space or team |

## 7. Upgrade and remove

```bash
pip install --upgrade "git+https://github.com/ruchiradnaik/self-maintaining-apis#subdirectory=factory"
```

Then open `factory setup` and press *Build the sandbox image* again. Remove: `pip uninstall softwarefactory`, delete `factory.toml` and the
`state_dir` (tasks, audit log, worktrees, saved sign-ins), and remove the chat app.
