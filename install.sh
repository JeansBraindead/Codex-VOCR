#!/bin/sh
# VOCR One-Shot-Installer (macOS / Linux)
#
#   curl -fsSL https://raw.githubusercontent.com/JeansBraindead/Codex-VOCR/main/install.sh | sh
#   sh install.sh [--yes] [--ref main]
#
# Ohne Rueckfragen:  curl -fsSL .../install.sh | VOCR_YES=1 sh
# Anderer Branch:    curl -fsSL .../install.sh | VOCR_REF=revamp sh
#
# Installiert: uv (falls noetig) -> `uv tool install vocr` -> MCP-Eintraege fuer
# Codex / Claude via `vocr hosts install`. Fasst keine Secrets an.

set -eu

VOCR_REPO="https://github.com/JeansBraindead/Codex-VOCR"
AUTO_YES="${VOCR_YES:-}"
GIT_REF="${VOCR_REF:-main}"

while [ $# -gt 0 ]; do
    case "$1" in
        -y|--yes) AUTO_YES=1 ;;
        --ref) shift; GIT_REF="${1:?--ref braucht einen Wert}" ;;
        --ref=*) GIT_REF="${1#--ref=}" ;;
        *) printf 'Unbekannte Option: %s\n' "$1" >&2; exit 2 ;;
    esac
    shift
done

case "$AUTO_YES" in 1|true|yes|ja|j|y) AUTO_YES=1 ;; *) AUTO_YES="" ;; esac

step() { printf '\033[36m[VOCR] %s\033[0m\n' "$1"; }
ok() { printf '\033[32m  [ok] %s\033[0m\n' "$1"; }
warn() { printf '\033[33m  [!] %s\033[0m\n' "$1"; }
die() { printf '\033[31m[VOCR] Fehler: %s\033[0m\n' "$1" >&2; exit 1; }
have() { command -v "$1" >/dev/null 2>&1; }

confirm() {
    [ -n "$AUTO_YES" ] && return 0
    # stdin is the script itself under `curl | sh`; ask the terminal instead.
    if [ -r /dev/tty ]; then
        printf '%s [J/n] ' "$1" > /dev/tty
        read -r answer < /dev/tty || return 1
    else
        return 1
    fi
    case "$answer" in ""|j|J|ja|Ja|y|Y|yes) return 0 ;; *) return 1 ;; esac
}

add_path() {
    [ -d "$1" ] || return 0
    case ":$PATH:" in *":$1:"*) ;; *) PATH="$1:$PATH"; export PATH ;; esac
}

local_source() {
    # Running from a VOCR checkout (sh install.sh)? Then install that folder.
    case "$0" in */install.sh|install.sh) ;; *) return 1 ;; esac
    dir=$(cd "$(dirname "$0")" 2>/dev/null && pwd) || return 1
    [ -f "$dir/pyproject.toml" ] && grep -Eq '^[[:space:]]*name[[:space:]]*=[[:space:]]*"vocr"' "$dir/pyproject.toml" || return 1
    printf '%s' "$dir"
}

SUMMARY=""
result() { # result ok|warn "text"
    if [ "$1" = ok ]; then ok "$2"; SUMMARY="$SUMMARY
  [ok] $2"; else warn "$2"; SUMMARY="$SUMMARY
  [!]  $2"; fi
}
show_summary() { echo ""; step "Zusammenfassung"; printf '%s\n' "$SUMMARY" | sed '1d'; }
fail() { result warn "$1"; show_summary; die "$2 Problem beheben und den Installer einfach erneut starten."; }

cat <<'BANNER'

  __     _____   ____ ____
  \ \   / / _ \ / ___|  _ \    Vision / Organize / Code / Review
   \ \ / / | | | |   | |_) |   Installer (kann gefahrlos erneut laufen)
    \ V /| |_| | |___|  _ <
     \_/  \___/ \____|_| \_\

BANNER

# 1) git
have git || fail "git fehlt" "Git wurde nicht gefunden. Installiere Git (z. B. 'xcode-select --install' oder 'sudo apt install git')."
result ok "git: $(command -v git)"

# 2) uv
if ! have uv; then
    confirm "uv (Python-Toolmanager von Astral) fehlt. Jetzt installieren?" || fail "uv fehlt" "uv wird benoetigt: https://docs.astral.sh/uv/getting-started/installation/"
    step "Installiere uv"
    if have curl; then
        curl -LsSf https://astral.sh/uv/install.sh | sh
    elif have wget; then
        wget -qO- https://astral.sh/uv/install.sh | sh
    else
        fail "uv fehlt" "Weder curl noch wget gefunden."
    fi
    add_path "$HOME/.local/bin"
    add_path "$HOME/.cargo/bin"
    have uv || fail "uv nicht im PATH" "uv wurde installiert, ist aber nicht im PATH. Neue Shell oeffnen."
fi
result ok "uv: $(command -v uv)"

# 3) vocr (--force: erneutes Ausfuehren aktualisiert einfach)
SOURCE=$(local_source || true)
[ -n "$SOURCE" ] || SOURCE="git+$VOCR_REPO@$GIT_REF"
step "Installiere VOCR aus $SOURCE"
uv tool install --force --python 3.12 "$SOURCE" || fail "vocr-Installation fehlgeschlagen" "'uv tool install' ist fehlgeschlagen (siehe oben)."
uv tool update-shell >/dev/null 2>&1 || true
add_path "$(uv tool dir --bin 2>/dev/null || true)"
have vocr || fail "vocr nicht im PATH" "VOCR wurde installiert, aber 'vocr' ist nicht im PATH. Neue Shell oeffnen und 'vocr hosts install' ausfuehren."
result ok "$(vocr --version 2>/dev/null || echo vocr): $(command -v vocr)"

# 4) Model-CLIs: Codex (Standard) oder Claude Code
if ! have codex && have npm; then
    if confirm "Codex CLI fehlt (Standard-Worker). Per npm installieren?"; then
        npm i -g @openai/codex || warn "npm-Installation fehlgeschlagen (evtl. Rechte). Manuell: npm i -g @openai/codex"
    fi
fi
if have codex; then
    result ok "codex: $(command -v codex)"
elif have claude; then
    result ok "codex fehlt, Claude Code wird genutzt (npm i -g @openai/codex fuer Codex)"
else
    result warn "codex fehlt (npm i -g @openai/codex, Node.js: https://nodejs.org)"
fi
if have claude; then result ok "claude: $(command -v claude) (optional)"; fi

# 5) Host-Apps eintragen (idempotent)
step "Trage VOCR bei Codex / Claude ein"
if vocr hosts install; then
    result ok "MCP-Eintraege fuer Codex / Claude"
else
    result warn "MCP-Eintraege unvollstaendig (spaeter erneut: vocr hosts install)"
fi

show_summary
echo ""
step "Naechste Schritte:"
if have codex; then echo "  Einmalig anmelden:   codex login"
elif have claude; then echo "  Claude als Worker:   vocr config provider claude   (im Projekt)"; fi
echo "  In der Shell:        cd <projekt> && vocr init && vocr vision \"<dein Ziel>\""
echo "  Codex App / Claude:  App neu starten, dann im Chat: \"Setze mit VOCR um: ...\""
echo "  Neue Shell oeffnen, falls 'vocr' dort noch nicht gefunden wird."
