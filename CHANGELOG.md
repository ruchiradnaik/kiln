# Changelog

## 1.6.1 (2026-12-21)

- **Host the team hub from setup**: *Chat platform* has *Team hub*: the hub's https address, your GitHub login (read from `gh` when
  left empty) and an optional Cloudflare tunnel token; Save writes `chat_platform = "kiln"` and `[kiln]` for you. Under it, *Invite
  someone* makes a one-time code (with *May start work* for `--trigger`) and says what your friend enters in *Join a team*.

## 1.6.0 (2026-12-20)

- **A shared team chat in the Kiln app** (PLAN_TEAM_CHAT.md C1, `chat_platform = "kiln"`): the hub's `kiln serve` keeps the team's
  threads in SQL (SQLite, or Postgres with `[kiln] db_url`), reads them as its chat platform, and serves them at `/c/` to each person's
  Kiln app. A teammate's message shows within a second (long polls, no websockets). Tokens are per person, stored hashed, rate-limited;
  plain HTTP is refused off the hub's machine.
- **Invites**: `kiln team invite <email> [--trigger]` prints a one-time code valid a day; `kiln team remove <login>` revokes at once.
  The Kiln app's *Join a team* (under *Machine check*) takes the hub's address and the code; the person's login is read from their own
  `gh api user`.
- **Groups, sections and people**: a group is a project (repositories, people, threads); only its owners add and remove people, and a
  member sees its threads from when they were added. Sections are each person's own sidebar folders. A group's *people* panel adds
  someone who joined or invites someone new; *Invite to repositories* asks GitHub for `push` per repo with the operator's sign-in, and
  shows Invited, Has access or Needs an admin. Removing someone keeps their repository access unless *Remove from repositories* is
  ticked, and then only for repos Kiln invited them to. Every change is an audit event naming who made it.
- This computer (`chat_platform = "local"`) is unchanged.

## 1.5.3 (2026-12-20)

1.5.2 was a version bump only; 1.5.3 carries everything below.

- **Your own Claude Code and Codex** (`agent_runtime = "host"`, the default): agents run from your install, in the task's worktree,
  with your login, settings, plugins and MCP servers. No Docker or OrbStack needed; `agent_runtime = "sandbox"` keeps the container.
  Kiln's secrets never reach the agent, and `git push`, `gh pr merge`, `gh pr ready`, `gh pr review` and `gh api` are denied as tools.
- **The Kiln skills are a Claude Code plugin**: setup installs `kiln@kiln` from the kiln marketplace; anyone can install it by hand
  (`claude plugin marketplace add ruchiradnaik/kiln`, then `claude plugin install kiln@kiln`). Prompts name a skill instead of pasting it.
- **One session per task** (SAFETY.md rule 11: Project, Feature, Task, Session, Worktree): the new `kiln:work` skill takes a request from
  triage through clarify, spec, split, plan and a test-first build in one Claude Code session, resumed for every rework round and only in
  the task's own worktree. Each task records its feature, a SUMMARY (requirements, decisions, done, open), its kind and its context
  size. A split gives every part its own session and worktree under the same feature.
- **Kiln keeps only what must not rest on a skill**: the gate on the real diff, the checks, locks on the files really changed, the blind
  review, the rework cap and the draft PR.
- **Codex is the only reviewer**: it is required at setup; `reviewer_agent` accepts only `"codex"`. The review skill is Codex's and is not
  in the plugin.
- **Models per kind of work**: `[models]` with `build`, `chat` and `review`, also in the setup window.
- **Recovery and compaction**: a task Kiln stopped mid-way continues at start-up in its own session, or goes to a person; a session past
  150k tokens of context is compacted before its next stage, keeping requirements, decisions and open issues.
- **Worktree retention**: a merged or closed task's worktree is removed after `worktree_retention_days` (7), and only when nothing in it is
  uncommitted or exists on no remote; no more forced removal on merge.
- **Updates show within 30 minutes**: the Kiln window asks GitHub when it opens and every 30 minutes, shows *Update* at the top
  right and raises one desktop notification per release; `kiln serve` checks hourly instead of daily.
- **Old threads find their project**: a thread from before projects is filed under the repo its conversation works in.
- **Fixed**: a run on this machine read Kiln's own stdin (the desktop app's bridge pipe); PR review comments said "Codex review" when
  Claude reviewed.

## 1.5.1 (2026-12-20)

- **Settings works in the desktop app**: Tauri added hashes to the pages' script and style policy, which switches off inline
  handlers, so Settings and every setup button did nothing. The app now keeps the pages' own policy, and the chat page uses no inline
  handlers at all.
- **Projects**: the chat's sidebar groups threads by project (each repository in kiln.toml); `+` starts a thread in a project, and
  Kiln works in that project's repository.
- **A bigger composer with Attach**: the message box sits higher, with a toolbar; *Attach* (desktop app) adds files, which Claude Code
  reads from `/uploads`, mounted read-only in the sandbox for that thread only (25 MB a file, 10 a message).

## 1.5.0 (2026-12-20)

- **The Kiln desktop app (Tauri), first part** (PLAN_DESKTOP_APP.md D1): `desktop/` holds a Tauri shell, a real Kiln app with Kiln's
  name and logo in the Dock and the menu bar, a tray icon (Open chat, Settings, Quit), and closing the chat keeps Kiln working. Its
  pages are the same chat and setup pages; their calls go to `kiln app-bridge`, the Python engine, as JSON lines.
- **The installers ship the desktop app** (D2): each release builds it for macOS (Apple silicon, Intel), Windows and Linux and
  attaches it to the release; `install.sh` and `install.ps1` install it next to the engine (the older launcher when a release has no
  app). *Update now* and `kiln update` run the installer for the new release, so the engine and the app update together.

## 1.4.0 (2026-12-20)

- **Replies show Kiln working**: the Kiln app shows each step Claude Code takes as it takes it ("Reading app/orders.py",
  "Running pytest -q"), then the answer, formatted (headings, lists, code), with the steps folded above it.
- **The chat is the app**: once set up with This computer, opening Kiln opens the chat; setup is *Settings* in the chat window.
  Closing Settings keeps Kiln running; closing the chat quits Kiln.
- **The installer lets go of the terminal**: on macOS and Linux it opens the Kiln app on its own and exits.

## 1.3.0 (2026-12-20)

- **The Kiln app is the chat**: with This computer, starting Kiln opens the chat in a desktop window of its own, in the setup window's
  design (and opening the app starts Kiln). Nothing listens on a port any more: the app and `kiln serve` share the chat tables in
  `<state_dir>/chat.db`. Pull requests show as cards; a mention of you or a question to you raises a desktop notification (macOS,
  Linux). The browser chat page from 1.1.0 is gone, and so are its earlier threads.
- **Update notices in chat**: a new release is posted in chat unasked, once, in the ops thread (the This computer chat always has one).
  In the Kiln app the notice has an *Update now* button.

## 1.2.0 (2026-12-20)

- **Updates**: `kiln update` installs the latest release. The setup window shows *Update to vX.Y.Z* when one is out and reopens Kiln
  after installing it; `kiln serve` tells each person once per release, in the thread where they next talk to Kiln.

## 1.1.0 (2026-12-20)

- **No chat app needed**: `chat_platform = "local"` serves a chat page at `http://127.0.0.1:<port>/local` from `kiln serve`. The setup
  window offers it first ("This computer") and asks for no public URL. Only this machine can reach the page.
- Links point at kiln.ruchiradnaik.dev.

## 1.0.1 (2026-12-08)

- **Windows**: `install.ps1` installs Kiln with no administrator rights and adds it to the Start menu (a windowed `kiln-app`, so no
  console flashes). Agents run in Docker Desktop. File claims, the sign-in commands and the engine checks work without POSIX-only APIs.
- **The site** offers the right install command for macOS · Linux or Windows.
- A command run before the first setup says to run `kiln setup` instead of printing a raw error.
- The macOS app and the Linux launcher read your shell's rc file, so tools on a PATH set there (nvm, OrbStack) are found.
- The log watcher tells a rotated log from the same one by its first line (ext4 can reuse a deleted file's inode).
- CI runs the tests and a real install on Linux, macOS and Windows for every commit.

## 1.0.0 (2026-12-08)

The first release of **Kiln** (formerly the software factory).

- **One-line install**: `curl -fsSL https://ruchiradnaik.github.io/kiln/install.sh | sh` installs the `kiln` command, a Kiln app and
  opens the setup wizard. No PyPI: each release installs from its tag on GitHub. Settings default to `~/.kiln/kiln.toml`.
- **The setup window never fails quietly**: Save stays disabled while anything required is missing and lists it; every refusal names
  its step and field; an existing config opens prefilled, keeps every setting the window does not show, and is backed up as `.bak`; a
  log file per repository can be watched from the window.
- **Self-healing from logs**: the log watcher tails OTel, JSON and text logs and opens incident tasks through the same pipeline.
- **Run live** on Google Chat: questions, builds from chat with the twin, and a log incident fixed through a Codex blind review.
- Fixes from the live runs: Google Chat thread keys, parked tasks resume when their files are free, PRs leave draft when CI and
  review pass, the base branch is synced from origin first, the Codex command line, failed reviews escalate instead of vanishing.
- **Renamed** to Kiln: `kiln` command (`factory` kept as an alias), `kiln.toml`, `.kiln-state/`, `kiln/<task>` branches,
  `@kiln` in chat (`@factory` still works). See INSTALL.md, "Upgrading from the software factory".
- Preview (opt-in): team runners on GitHub Actions, with a GitHub-hosted fallback for incident fixes.
