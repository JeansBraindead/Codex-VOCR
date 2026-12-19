# VOCR-Plugin (Codex App / CLI, Claude Code)

Dieses Plugin bringt den VOCR-Skill und den VOCR-MCP-Server (`vocr serve-mcp`)
in die Codex App, die Codex CLI und Claude Code.

**Voraussetzung:** Die `vocr`-CLI muss installiert und im `PATH` sein. Das
erledigt der One-Shot-Installer (siehe Haupt-README).

## Empfohlen: Installer + `vocr hosts install`

Der robusteste Weg ist der Installer. Er ruft am Ende `vocr hosts install` auf,
das den MCP-Server mit dem **absoluten** Pfad der `vocr`-Datei bei Codex,
Claude Code und Claude Desktop eintraegt und den Skill kopiert. Das funktioniert
auch, wenn die Host-App einen anderen `PATH` sieht als deine Shell.

```sh
vocr hosts install          # user-weit
vocr hosts install --project .   # nur fuer dieses Projekt
vocr hosts status
```

## Alternative: als Plugin installieren

Dieses Repo ist gleichzeitig ein Plugin-Marketplace:

- Codex: `.agents/plugins/marketplace.json` (Plugin-Quelle `./plugin/vocr`).
  Repo als Marketplace hinzufuegen und das Plugin "VOCR" installieren.
- Claude Code:
  ```
  /plugin marketplace add JeansBraindead/Codex-VOCR
  /plugin install vocr@vocr
  ```

Das Plugin startet `vocr serve-mcp` ueber den `PATH`. Findet die Host-App
`vocr` nicht, nimm den Weg oben (`vocr hosts install`).
