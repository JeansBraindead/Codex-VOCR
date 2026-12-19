# VOCR One-Shot-Installer (Windows)
#
#   irm https://raw.githubusercontent.com/JeansBraindead/Codex-VOCR/main/install.ps1 | iex
#   powershell -ExecutionPolicy Bypass -File .\install.ps1 [-Yes] [-Ref main]
#
# Ohne Rueckfragen per iex:  $env:VOCR_YES = "1"; irm ... | iex
# Anderer Branch/Tag per iex: $env:VOCR_REF = "revamp"; irm ... | iex
#
# Installiert: uv (falls noetig) -> `uv tool install vocr` -> MCP-Eintraege fuer
# Codex / Claude via `vocr hosts install`. Fasst keine Secrets an.

param(
    [switch]$Yes,
    [string]$Ref = ""
)

$VocrRepo = "https://github.com/JeansBraindead/Codex-VOCR"

function Write-Step([string]$Message) { Write-Host "[VOCR] $Message" -ForegroundColor Cyan }
function Write-Ok([string]$Message) { Write-Host "  [ok] $Message" -ForegroundColor Green }
function Write-Warn([string]$Message) { Write-Host "  [!] $Message" -ForegroundColor Yellow }

function Test-Command([string]$Name) { return [bool](Get-Command $Name -ErrorAction SilentlyContinue) }

function Confirm-Step([string]$Question, [bool]$AutoYes) {
    if ($AutoYes) { return $true }
    try { $answer = Read-Host "$Question [J/n]" } catch { return $false }
    return ($answer -eq "" -or $answer -match '^(?i:j|ja|y|yes)$')
}

function Add-SessionPath([string]$Dir) {
    if ($Dir -and (Test-Path $Dir) -and -not (($env:Path -split ';') -contains $Dir)) {
        $env:Path = "$Dir;$env:Path"
    }
}

function Update-SessionPath {
    $machine = [Environment]::GetEnvironmentVariable("Path", "Machine")
    $user = [Environment]::GetEnvironmentVariable("Path", "User")
    $env:Path = "$machine;$user;$env:Path"
    Add-SessionPath (Join-Path $HOME ".local\bin")
    Add-SessionPath (Join-Path $HOME ".cargo\bin")
}

function Get-LocalSource {
    # Running from a VOCR checkout? Then install that folder instead of GitHub.
    if (-not $PSScriptRoot) { return $null }
    $pyproject = Join-Path $PSScriptRoot "pyproject.toml"
    if ((Test-Path $pyproject) -and (Select-String -Path $pyproject -Pattern '^\s*name\s*=\s*"vocr"' -Quiet)) {
        return $PSScriptRoot
    }
    return $null
}

$script:Summary = New-Object System.Collections.ArrayList

function Add-Result([bool]$Ok, [string]$Text) {
    [void]$script:Summary.Add([pscustomobject]@{ Ok = $Ok; Text = $Text })
    if ($Ok) { Write-Ok $Text } else { Write-Warn $Text }
}

function Show-Summary {
    Write-Host ""
    Write-Step "Zusammenfassung"
    foreach ($item in $script:Summary) {
        if ($item.Ok) { Write-Host "  [ok] $($item.Text)" -ForegroundColor Green }
        else { Write-Host "  [!]  $($item.Text)" -ForegroundColor Yellow }
    }
}

function Install-Vocr([bool]$AutoYes, [string]$GitRef) {
    $ErrorActionPreference = "Stop"
    Write-Host @"

  __     _____   ____ ____
  \ \   / / _ \ / ___|  _ \    Vision / Organize / Code / Review
   \ \ / / | | | |   | |_) |   Installer (kann gefahrlos erneut laufen)
    \ V /| |_| | |___|  _ <
     \_/  \___/ \____|_| \_\

"@ -ForegroundColor Cyan

    # 1) git
    if (-not (Test-Command git)) {
        if ((Test-Command winget) -and (Confirm-Step "Git fehlt. Per winget installieren?" $AutoYes)) {
            & winget install --id Git.Git --exact --accept-source-agreements --accept-package-agreements
            Update-SessionPath
        }
        if (-not (Test-Command git)) {
            Add-Result $false "git fehlt"
            throw "Git wurde nicht gefunden. Installiere Git (https://git-scm.com/download/win), oeffne ein neues Fenster und starte den Installer erneut."
        }
    }
    Add-Result $true "git: $((Get-Command git).Source)"

    # 2) uv
    if (-not (Test-Command uv)) {
        if (-not (Confirm-Step "uv (Python-Toolmanager von Astral) fehlt. Jetzt installieren?" $AutoYes)) {
            Add-Result $false "uv fehlt"
            throw "uv wird benoetigt. Manuell: https://docs.astral.sh/uv/getting-started/installation/"
        }
        Write-Step "Installiere uv"
        Invoke-RestMethod https://astral.sh/uv/install.ps1 | Invoke-Expression
        Update-SessionPath
        if (-not (Test-Command uv)) {
            Add-Result $false "uv installiert, aber nicht im PATH"
            throw "uv wurde installiert, ist aber nicht im PATH. Neues PowerShell-Fenster oeffnen und den Installer erneut starten."
        }
    }
    Add-Result $true "uv: $((Get-Command uv).Source)"

    # 3) vocr (--force: erneutes Ausfuehren aktualisiert einfach)
    $source = Get-LocalSource
    if (-not $source) { $source = "git+$VocrRepo@$GitRef" }
    Write-Step "Installiere VOCR aus $source"
    & uv tool install --force --python 3.12 $source
    if ($LASTEXITCODE -ne 0) {
        Add-Result $false "vocr-Installation fehlgeschlagen"
        throw "``uv tool install`` ist fehlgeschlagen (siehe Ausgabe oben)."
    }
    & uv tool update-shell | Out-Null
    $binDir = (& uv tool dir --bin)
    if ($binDir) { Add-SessionPath "$binDir".Trim() }
    $vocr = Get-Command vocr -ErrorAction SilentlyContinue
    if (-not $vocr) {
        Add-Result $false "vocr installiert, aber nicht im PATH"
        throw "VOCR wurde installiert, aber ``vocr`` ist nicht im PATH. Neues Fenster oeffnen und ``vocr hosts install`` ausfuehren."
    }
    Add-Result $true "vocr $((& $vocr.Source --version) -replace '^vocr ', ''): $($vocr.Source)"

    # 4) Model-CLIs: Codex (Standard) oder Claude Code
    if (-not (Test-Command codex)) {
        if ((Test-Command npm) -and (Confirm-Step "Codex CLI fehlt (Standard-Worker). Per npm installieren?" $AutoYes)) {
            & npm i -g @openai/codex
            Update-SessionPath
        }
    }
    $hasCodex = Test-Command codex
    $hasClaude = Test-Command claude
    if ($hasCodex) { Add-Result $true "codex: $((Get-Command codex).Source)" }
    else { Add-Result $hasClaude "codex fehlt (npm i -g @openai/codex, Node.js: https://nodejs.org)" }
    if ($hasClaude) { Add-Result $true "claude: $((Get-Command claude).Source) (optional)" }

    # 5) Host-Apps eintragen (idempotent)
    Write-Step "Trage VOCR bei Codex / Claude ein"
    & $vocr.Source hosts install
    Add-Result ($LASTEXITCODE -eq 0) "MCP-Eintraege fuer Codex / Claude (spaeter erneut: vocr hosts install)"

    Show-Summary
    Write-Host ""
    Write-Step "Naechste Schritte:"
    if ($hasCodex) { Write-Host "  Einmalig anmelden:   codex login" }
    elseif ($hasClaude) { Write-Host "  Claude als Worker:   vocr config provider claude   (im Projekt)" }
    Write-Host "  In der Shell:        cd <projekt>; vocr init; vocr vision `"<dein Ziel>`""
    Write-Host "  Codex App / Claude:  App neu starten, dann im Chat: `"Setze mit VOCR um: ...`""
    Write-Host "  Neues Terminal oeffnen, falls ``vocr`` dort noch nicht gefunden wird."
}

$autoYes = $Yes.IsPresent -or ($env:VOCR_YES -match '^(1|true|yes|ja|j|y)$')
$gitRef = if ($Ref) { $Ref } elseif ($env:VOCR_REF) { $env:VOCR_REF } else { "main" }

try {
    Install-Vocr $autoYes $gitRef
} catch {
    Show-Summary
    Write-Host ""
    Write-Host "[VOCR] Fehler: $($_.Exception.Message)" -ForegroundColor Red
    Write-Host "[VOCR] Problem beheben und den Installer einfach erneut starten." -ForegroundColor Red
    # `exit` would close the user's window when run via `irm | iex`; only exit in -File mode.
    if ($PSCommandPath) { exit 1 }
}
