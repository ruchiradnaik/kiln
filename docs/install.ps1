# Kiln installer for Windows.
#
#   powershell -ExecutionPolicy ByPass -c "irm https://kiln.ruchiradnaik.dev/install.ps1 | iex"
#
# Installs the `kiln` command with uv (an isolated Python 3.13 install of one tagged release, from GitHub), adds Kiln to the Start menu,
# then opens the setup wizard. Running it again upgrades in place. Nothing here needs administrator rights. Read it before you run it.
#
# Settings (environment variables):
#   KILN_REF=v1.5.0        the release to install (a tag, a branch or a commit)
#   KILN_SOURCE=...        a full uv source instead, e.g. git+file:///C:/src/kiln@branch (for testing)
#   KILN_NO_APP=1          skip the Start menu entry
#   KILN_NO_SETUP=1        do not open the setup wizard at the end

$ErrorActionPreference = 'Stop'
$KilnRef = if ($env:KILN_REF) { $env:KILN_REF } else { 'v1.5.0' }
$Source = if ($env:KILN_SOURCE) { $env:KILN_SOURCE } else { "git+https://github.com/ruchiradnaik/kiln@$KilnRef" }
$Site = 'https://kiln.ruchiradnaik.dev'

function Say([string]$m) { Write-Host "==> $m" -ForegroundColor Green }
function Note([string]$m) { Write-Host "    $m" }
# `throw`, not `exit`: under `irm | iex` an exit would close the person's PowerShell window with the message still in it.
function Fail([string]$m) { Write-Host "error: $m" -ForegroundColor Red; throw "Kiln was not installed: $m" }

if (-not (Get-Command git -ErrorAction SilentlyContinue)) {
    Fail "git is missing. Install Git for Windows (winget install --id Git.Git -e), open a new PowerShell, and run this again."
}

if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
    Say "Installing uv, Astral's Python tool installer (https://docs.astral.sh/uv/)"
    powershell -NoProfile -ExecutionPolicy ByPass -Command "irm https://astral.sh/uv/install.ps1 | iex"
    if ($LASTEXITCODE -ne 0) { Fail "the uv installer failed. Install uv yourself (https://docs.astral.sh/uv/), then run this again." }
    $env:Path = "$env:USERPROFILE\.local\bin;$env:Path"
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) { Fail "uv was installed but is not on PATH. Open a new PowerShell and run this again." }
}

Say "Installing Kiln ($KilnRef)"
uv tool install --force --python 3.13 $Source
if ($LASTEXITCODE -ne 0) { Fail "could not install Kiln from $Source." }
$Bin = (uv tool dir --bin).Trim()
$Kiln = Join-Path $Bin 'kiln.exe'
$KilnApp = Join-Path $Bin 'kiln-app.exe'
if (-not (Test-Path $Kiln)) { Fail "the install finished but $Kiln is missing." }
Note "$(& $Kiln --version) at $Kiln"
if (($env:Path -split ';') -notcontains $Bin) {
    uv tool update-shell | Out-Null
    $env:Path = "$Bin;$env:Path"
    Note "Added $Bin to your PATH. New terminals will find kiln; this one already does."
}

$Desktop = $null
if ($env:KILN_NO_APP -ne '1') {
    # The desktop app (desktop/, built for each release): a per-user installer, run silently. It adds its own Start menu entry.
    $Setup = Join-Path $env:TEMP 'Kiln-setup.exe'
    try {
        Invoke-WebRequest "https://github.com/ruchiradnaik/kiln/releases/download/$KilnRef/Kiln-windows-x64-setup.exe" -OutFile $Setup -UseBasicParsing
        $p = Start-Process -FilePath $Setup -ArgumentList '/S' -Wait -PassThru
        $Exe = Join-Path $env:LOCALAPPDATA 'Kiln\Kiln.exe'
        if ($p.ExitCode -eq 0 -and (Test-Path $Exe)) { $Desktop = $Exe; Note "The Kiln desktop app, $KilnRef." }
    } catch { Note "(no desktop app for $KilnRef yet: adding the simple Start menu entry, which opens the same windows)" }
}
if ($env:KILN_NO_APP -ne '1' -and -not $Desktop) {
    Say "Adding Kiln to the Start menu"
    $Dir = Join-Path $env:LOCALAPPDATA 'Kiln'
    New-Item -ItemType Directory -Force -Path $Dir | Out-Null
    $Icon = Join-Path $Dir 'kiln.ico'
    try { Invoke-WebRequest "$Site/assets/kiln.ico" -OutFile $Icon -UseBasicParsing } catch { Note "(no icon: could not fetch it; Kiln still works)" }
    $Lnk = Join-Path ([Environment]::GetFolderPath('Programs')) 'Kiln.lnk'
    $Shell = New-Object -ComObject WScript.Shell
    $Short = $Shell.CreateShortcut($Lnk)
    $Short.TargetPath = if (Test-Path $KilnApp) { $KilnApp } else { $Kiln }
    if (-not (Test-Path $KilnApp)) { $Short.Arguments = 'setup' }
    $Short.WorkingDirectory = $env:USERPROFILE
    $Short.Description = 'Set up and run Kiln, the software factory in your team''s chat'
    if (Test-Path $Icon) { $Short.IconLocation = $Icon }
    $Short.Save()
    Note "Open Kiln from the Start menu."
}

Say "Kiln is installed. Your settings live in $env:USERPROFILE\.kiln\kiln.toml once you save them."
Note "Kiln runs its agents in Docker Desktop (WSL 2 backend); the setup wizard checks for it."
if ($env:KILN_NO_SETUP -ne '1') {
    Say "Opening the setup wizard"
    if ($Desktop) { Start-Process -FilePath $Desktop }
    elseif (Test-Path $KilnApp) { Start-Process -FilePath $KilnApp } else { Start-Process -FilePath $Kiln -ArgumentList 'setup' }
} else {
    Note "Run 'kiln setup' to open the setup wizard."
}
