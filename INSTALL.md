# Install

**Sign-in is by subscription only: the factory never uses an API key.** One Claude token and one Codex login belong to whoever runs `factory serve`, and everyone in `triggerers` shares them (their own accounts are never touched). Check your plan's terms allow a shared service before you rely on this.

The factory is a Python package you run yourself, for one developer or a whole team. It keeps your code on your machines: agents run in a
local Docker sandbox, and the only services it talks to are your git host, Google Chat, and the model APIs.

**Status:** nothing here has been run end to end against a live Chat app, Codex or OrbStack yet. The steps below follow each product's docs;
where a step is a guess it says so. If one fails, `factory doctor` and `blocked.log` (below) say what.

## 1. What you need

| Need | Check |
|---|---|
| Python 3.13+ and git | `python3 --version`, `git --version` |
| GitHub access for pushing and opening PRs | `gh auth login`, then `gh auth status` |
| OrbStack (macOS) or Docker | `orb start` / `docker info` |
| Claude sign-in, for the builder | a Claude subscription: run `claude setup-token` and set `CLAUDE_CODE_OAUTH_TOKEN` |
| A second model for the reviewer (recommended) | Codex: run `codex login` (ChatGPT/Codex subscription). No Codex? Use `reviewer_agent = "claude"` |
| Google Chat (Google Workspace) | a space for the factory, and rights to create a Chat app in a Google Cloud project |

## 2. Install and configure

```bash
pip install "git+https://github.com/ruchiradnaik/self-maintaining-apis#subdirectory=factory"
factory init
```

`factory init` checks the machine, asks a few questions (just you or a team, who may start work, your repos, reviewer, the Chat app) and
writes `factory.toml`. It never writes a secret into the file: it also signs you in (below), saving the Claude token in `.factory-state/sign-in.env` (mode 0600, ignored by git). Everything it asks is also a plain key you can edit: see
[factory.example.toml](factory.example.toml).

Build the sandbox image once (it holds Claude Code, Codex and the egress proxy):

```bash
orb start                     # macOS; with Docker Desktop or Linux, make sure `docker info` works
factory sandbox-build
```

### Sign-in (subscription only, no API keys)

- **Claude (builder):** `factory init` tells you to run `claude setup-token` and asks for the token it prints. It is saved privately and loaded
  every time a `factory` command runs. Or set `CLAUDE_CODE_OAUTH_TOKEN` yourself.
- **Codex (reviewer):** `factory init` runs `codex login` for you (browser sign-in) if Codex is installed (`npm install -g @openai/codex`).

## 3. The Google Chat app

1. In a Google Cloud project, enable the **Google Chat API**. Note the project **number**: it is `audience` in `factory.toml`, and every
   request is checked against it.
2. Chat API → **Configuration**: give the app a name (`factory`), set the connection to an **HTTP endpoint URL**
   `https://<your host>/chat`, and make it available to your space or team.
3. In the space: **Apps & integrations → Webhooks → add webhook**, copy its URL, and put it in the environment variable `factory init`
   named (for example `export FACTORY_WEBHOOK_AAAA=<url>`). The URL is a secret: never commit it. The space id is the `AAAA` in `spaces/AAAA`.
4. Add the app to the space.
5. The endpoint must be reachable over HTTPS. The factory listens on `127.0.0.1:<port>` only; put a reverse proxy or a tunnel in front
   (Cloudflare Tunnel, ngrok, Caddy, nginx). Set `[gchat] host = "0.0.0.0"` only if the proxy is on another machine.

shortcuts you should know: one webhook per space; a reply in a thread must @mention `@factory` to reach the app.

## 4. Run it

```bash
factory -c factory.toml doctor     # repo, sandbox, builder and reviewer credentials
factory -c factory.toml serve
```

In the space: `@factory build fix the 500 on GET /users/{id}`. The thread shows the plan, any questions, and the draft PR with its merge
brief. Reply `@factory go` to approve a spec or a twin's proposal. **You merge the PR; the factory never does.**

Keep `serve` running with your service manager. A minimal systemd unit:

```ini
[Service]
WorkingDirectory=/srv/factory
EnvironmentFile=/srv/factory/.env          # CLAUDE_CODE_OAUTH_TOKEN, FACTORY_WEBHOOK_*
ExecStart=/usr/local/bin/factory -c factory.toml serve
Restart=on-failure
```

On macOS use a launchd agent with the same command and environment.

## 5. Solo or team

- **Solo:** one email in `triggerers`. The reviewer is your second pair of eyes. A twin is optional (`@factory twin on`): it talks your request
  through before building.
- **Team:** list every person who may start work in `triggerers`. Each developer decides for themselves whether to have a twin
  (`@factory twin on` / `off`; it is never on by default). Add a `CODEOWNERS` file so twins know who owns what. Several repos go in
  `[repos.<name>]`: a request names one, or the factory asks.

## 6. When something is wrong

| Symptom | Look at |
|---|---|
| `doctor` says no sign-in | Claude: `claude setup-token`, then set `CLAUDE_CODE_OAUTH_TOKEN`. Codex: `codex login` (a login that is months old needs doing again) |
| A task escalates with "triage failed" or the agent errors | `factory diagnose <task>`; the sandbox log `~/.softwarefactory/sandbox/blocked.log` lists any host the proxy refused (a missing API host is the usual cause) |
| Chat messages never arrive | the app's endpoint URL, then `serve` stderr; a 401 means the audience or the app's signing does not match |
| Nothing posts back | the webhook env var for that space, and that the app is in the space |

## 7. Upgrade and remove

```bash
pip install --upgrade "git+https://github.com/ruchiradnaik/self-maintaining-apis#subdirectory=factory"
factory sandbox-build
```

Remove: `pip uninstall softwarefactory`, delete `factory.toml` and the `state_dir` (tasks, audit log, worktrees), and remove the Chat app.
