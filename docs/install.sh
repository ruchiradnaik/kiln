#!/bin/sh
# Kiln installer.
#
#   curl -fsSL https://kiln.ruchiradnaik.dev/install.sh | sh
#
# Installs the `kiln` command with uv (an isolated Python 3.13 install of one tagged release, from GitHub), adds a Kiln app
# (macOS: ~/Applications/Kiln.app; Linux: a desktop entry), then opens the setup wizard. Running it again upgrades in place.
# Nothing here needs sudo. Read it before you run it: it is short on purpose.
#
# Settings (environment variables):
#   KILN_REF=v1.4.0        the release to install (a tag, a branch or a commit)
#   KILN_SOURCE=...        a full uv source instead, e.g. git+file:///path/to/kiln@branch (for testing)
#   KILN_NO_APP=1          skip the desktop app
#   KILN_NO_SETUP=1        do not open the setup wizard at the end
set -eu

KILN_REF="${KILN_REF:-v1.4.0}"
KILN_SOURCE="${KILN_SOURCE:-git+https://github.com/ruchiradnaik/kiln@${KILN_REF}}"
SITE="https://kiln.ruchiradnaik.dev"
RELEASES="https://github.com/ruchiradnaik/kiln/releases/download"

say() { printf '\033[32m==>\033[0m %s\n' "$*"; }
note() { printf '    %s\n' "$*"; }
die() {
	printf '\033[31merror:\033[0m %s\n' "$*" >&2
	exit 1
}

os=$(uname -s)
case "$os" in
Darwin | Linux) ;;
*) die "this installer is for macOS and Linux. On Windows, run in PowerShell: irm https://kiln.ruchiradnaik.dev/install.ps1 | iex" ;;
esac

command -v git >/dev/null 2>&1 || die "git is missing. macOS: run 'xcode-select --install'. Linux: install git with your package manager."
command -v curl >/dev/null 2>&1 || die "curl is missing. Install it with your package manager, then run this again."

if ! command -v uv >/dev/null 2>&1; then
	say "Installing uv, Astral's Python tool installer (https://docs.astral.sh/uv/)"
	curl -LsSf https://astral.sh/uv/install.sh | sh || die "the uv installer failed. Install uv yourself (https://docs.astral.sh/uv/), then run this again."
	PATH="$HOME/.local/bin:$PATH"
	export PATH
	command -v uv >/dev/null 2>&1 || die "uv was installed but is not on PATH. Open a new terminal and run this again."
fi

say "Installing Kiln ($KILN_REF)"
uv tool install --force --python 3.13 "$KILN_SOURCE" || die "could not install Kiln from $KILN_SOURCE."
BIN=$(uv tool dir --bin)
KILN="$BIN/kiln"
[ -x "$KILN" ] || die "the install finished but $KILN is missing."
note "$("$KILN" --version) at $KILN"
case ":$PATH:" in
*":$BIN:"*) ;;
*)
	uv tool update-shell >/dev/null 2>&1 || true
	note "Added $BIN to your PATH for new terminals. In this one, run: export PATH=\"$BIN:\$PATH\""
	;;
esac

if [ "${KILN_NO_APP:-}" != 1 ]; then
	if [ "$os" = Darwin ]; then
		say "Adding Kiln to ~/Applications"
		APP="$HOME/Applications/Kiln.app"
		# The desktop app (desktop/, built for each release). curl does not quarantine what it downloads, so macOS opens it unsigned.
		case "$(uname -m)" in arm64) ARCH=arm64 ;; *) ARCH=x64 ;; esac
		TMP=$(mktemp -d)
		if curl -fsSL "$RELEASES/$KILN_REF/Kiln-macos-$ARCH.app.tar.gz" -o "$TMP/app.tgz" 2>/dev/null &&
			tar -xzf "$TMP/app.tgz" -C "$TMP" && [ -d "$TMP/Kiln.app" ]; then
			rm -rf "$APP"
			mkdir -p "$HOME/Applications"
			mv "$TMP/Kiln.app" "$APP"
			note "The Kiln desktop app, $KILN_REF."
		else
			note "(no desktop app for $KILN_REF yet: adding the simple launcher, which opens the same windows)"
			rm -rf "$APP"
			mkdir -p "$APP/Contents/MacOS" "$APP/Contents/Resources"
			cat >"$APP/Contents/Info.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
 <key>CFBundleName</key><string>Kiln</string>
 <key>CFBundleDisplayName</key><string>Kiln</string>
 <key>CFBundleIdentifier</key><string>io.github.ruchiradnaik.kiln</string>
 <key>CFBundleVersion</key><string>${KILN_REF#v}</string>
 <key>CFBundleShortVersionString</key><string>${KILN_REF#v}</string>
 <key>CFBundlePackageType</key><string>APPL</string>
 <key>CFBundleExecutable</key><string>Kiln</string>
 <key>CFBundleIconFile</key><string>kiln</string>
 <key>LSMinimumSystemVersion</key><string>12.0</string>
 <key>NSHighResolutionCapable</key><true/>
</dict></plist>
EOF
			# An app opened from Finder gets a bare PATH. An interactive login shell reads both the profile and the rc file (nvm, where
			# npm puts claude and codex, and OrbStack usually add themselves to the rc file), so the wizard finds what a terminal finds.
			cat >"$APP/Contents/MacOS/Kiln" <<EOF
#!/bin/sh
exec "\${SHELL:-/bin/zsh}" -ilc 'exec "$KILN" setup' </dev/null
EOF
			chmod +x "$APP/Contents/MacOS/Kiln"
			curl -fsSL "$SITE/assets/kiln.icns" -o "$APP/Contents/Resources/kiln.icns" 2>/dev/null || note "(no app icon: could not fetch it; the app still works)"
			touch "$APP"
		fi
		rm -rf "$TMP"
		note "Open Kiln from Launchpad, Spotlight or ~/Applications."
	else
		say "Adding a Kiln desktop entry"
		DIR="${XDG_DATA_HOME:-$HOME/.local/share}"
		mkdir -p "$DIR/applications" "$DIR/icons/hicolor/512x512/apps"
		curl -fsSL "$SITE/assets/kiln-512.png" -o "$DIR/icons/hicolor/512x512/apps/kiln.png" 2>/dev/null || true
		mkdir -p "$DIR/kiln"
		if curl -fsSL "$RELEASES/$KILN_REF/Kiln-linux-x64.AppImage" -o "$DIR/kiln/Kiln.AppImage.new" 2>/dev/null; then
			mv "$DIR/kiln/Kiln.AppImage.new" "$DIR/kiln/Kiln.AppImage"
			chmod +x "$DIR/kiln/Kiln.AppImage"
			note "The Kiln desktop app, $KILN_REF."
		else
			rm -f "$DIR/kiln/Kiln.AppImage.new"
		fi
		cat >"$DIR/kiln/launch" <<EOF
#!/bin/sh
[ -x "$DIR/kiln/Kiln.AppImage" ] && exec "$DIR/kiln/Kiln.AppImage"
exec "\${SHELL:-/bin/sh}" -ilc 'exec "$KILN" setup' </dev/null
EOF
		chmod +x "$DIR/kiln/launch"
		cat >"$DIR/applications/kiln.desktop" <<EOF
[Desktop Entry]
Type=Application
Name=Kiln
Comment=Set up and run Kiln, the software factory in your team's chat
Exec=$DIR/kiln/launch
Icon=kiln
Terminal=false
Categories=Development;
EOF
		note "The setup window needs GTK or Qt for Python (pywebview). If it does not open, see $SITE/#requirements"
	fi
fi

say "Kiln is installed. Your settings live in ~/.kiln/kiln.toml once you save them."
if [ "${KILN_NO_SETUP:-}" != 1 ]; then
	say "Opening Kiln"
	# the app runs on its own, so this terminal is free (and can close) once the window is up
	if [ "$os" = Darwin ] && [ -d "${APP:-}" ]; then
		open "$APP" && exit 0
	elif [ -x "${DIR:-}/kiln/launch" ] && command -v setsid >/dev/null 2>&1; then
		setsid "$DIR/kiln/launch" >/dev/null 2>&1 </dev/null &
		exit 0
	fi
	exec "$KILN" setup </dev/null
fi
note "Run 'kiln setup' to open the setup wizard."
