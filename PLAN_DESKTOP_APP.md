# Plan 4: Kiln as a real desktop app (Tauri)

Kiln's windows today are pywebview windows opened by a Python process. macOS sees that process as `python`: the Dock and the app
switcher show Python's name, the Kiln app icon in `~/Applications` is only a shell script that starts it, and Kiln quits with its
last window. Setting the name and icon from inside Python was tried on 2026-12-20 and LaunchServices still reports `python`: only
a real app bundle fixes it.

Henchly already ships a Tauri app that does this (`grok-bot-opensource/apps/desktop`): a small Rust shell, the UI as static files,
and the engine as a sidecar process. Kiln does the same.

Status: decided 2026-12-20. D1 and D2 built 2026-12-20 (desktop/, .github/workflows/desktop.yml), not released yet; D3 not built.

## Shape

```
 Kiln.app (Tauri, Rust)                                   kiln (Python, installed with uv as today)
 ├─ windows: chat (main), settings                        kiln app-bridge   one JSON line in, one out, over stdio
 │   pages: setup_ui/chat.html, setup_ui/index.html  ──▶   Api, Bridge, ChatBridge: the same methods the pages call today
 ├─ tray icon: Open chat, Settings, Quit                  kiln serve        started and stopped by the bridge, as today
 └─ plugins: notification, autostart, opener, shell
```

- **The engine stays Python.** Pipeline, sandbox, chat tables, sign-ins: unchanged. Rust does only windows, the tray, start at login,
  notifications and opening links.
- **The pages stay as they are.** A shim at the top of each page gives them the `window.pywebview.api` they use today, backed by
  Tauri's `invoke`, so `chat.html` and `index.html` run unchanged in both shells while we move.
- **One bridge process.** The shell starts `kiln app-bridge` and passes each call through as a JSON line
  (`{"id", "window", "method", "args"}`); the answer comes back on the same pipe. Window effects (open the chat, show Settings,
  folder picker, quit) are part of the answer and the shell acts on them.
- **Secrets stay where they are.** The bridge reads and writes the 0600 secrets file; nothing passes through Rust or the page.

## What the app does

- Opening Kiln opens the chat, or setup on a first run. The Dock, the app switcher and the menu bar say Kiln, with Kiln's logo.
- Closing the chat window hides it: Kiln keeps working and notifying. Clicking Kiln in the Dock or the tray brings the chat back.
  Quit is Cmd+Q or the tray's Quit.
- Start at login is a setting, on by default for This computer.
- Notifications go through the system (Tauri's notification plugin), on macOS, Windows and Linux.

## Shipping

- CI builds the shell for macOS (Apple silicon and Intel), Windows and Linux on each release tag, and attaches `Kiln.app.tar.gz`,
  the Windows installer and the Linux AppImage to the GitHub release, as Henchly's `desktop.yml` does.
- `install.sh` and `install.ps1` still install the engine with uv, then download the shell for the same tag with curl or
  PowerShell and put it in `~/Applications` (macOS), the Start menu (Windows) or `~/.local` (Linux).
- *Update now* runs the installer's two steps for the new tag (engine, then shell) and restarts the app.

## Phases

1. **D1. The shell, on macOS.** Tauri app with the two windows, the shim, `kiln app-bridge`, Dock name and icon, hide on close,
   tray. Done when: the Dock shows Kiln with its logo, closing the chat keeps Kiln running, and the chat works as it does today.
2. **D2. Shipping.** CI builds for the three systems; the installers fetch the shell; *Update now* updates both parts.
   Done when: a clean Mac installs with the one-line command and the app opens with no Gatekeeper prompt.
3. **D3. The rest.** Start at login, system notifications, Windows and Linux checked on real machines. pywebview is removed.

## Decisions (2026-12-20)

- DA-Q1. **The engine stays Python; Tauri is the shell.**
- DA-Q2. **Unsigned, installed by the one-line command** so macOS does not quarantine it. A Developer ID waits for a downloadable `.dmg`.
- DA-Q3. **Closing the chat keeps Kiln running in the tray;** Quit is Cmd+Q or the tray.
- DA-Q4. **Start at login is on by default** for This computer.
