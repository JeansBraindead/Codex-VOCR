# VOCR

[English](README.md) · **Deutsch**

**Vision / Organize / Code / Review**: aus einem Auftrag wird ein geprüfter,
lokaler Merge. VOCR klärt zuerst, *was* du willst, plant kleine Tasks, lässt
Codex- (Standard) oder Claude-Worker isoliert in Git-Worktrees arbeiten,
prüft mit harten Gates plus KI-Review und übernimmt nur, was du freigibst.

- Eine Python-CLI, kein GUI, keine API-Keys in VOCR (Login macht die Model-CLI).
- Zwei Eingänge auf denselben Kern: **Shell** (`vocr ...`) und **Plugin/MCP**
  für die Codex App, Codex CLI, Claude Code und Claude Desktop.
- Inspiriert von [VOIT](https://github.com/yesitsfebreeze/voit); eigenständige
  Umsetzung, kein VOIT-Code übernommen.

## Installation (ein Befehl)

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/JeansBraindead/Codex-VOCR/main/install.ps1 | iex
```

macOS / Linux:

```sh
curl -fsSL https://raw.githubusercontent.com/JeansBraindead/Codex-VOCR/main/install.sh | sh
```

Der Installer prüft Git, installiert bei Bedarf [uv](https://docs.astral.sh/uv/),
installiert VOCR als Tool (`uv tool install`, Python 3.12 wird bei Bedarf
mitgebracht), bietet die Codex CLI an und trägt VOCR mit `vocr hosts install`
bei Codex / Claude ein. Ohne Rückfragen: `VOCR_YES=1`. Anderer Branch/Tag:
`VOCR_REF=<ref>`. Aus einem Checkout: `powershell -ExecutionPolicy Bypass -File .\install.ps1`
bzw. `sh install.sh`.

Danach einmalig: `codex login` (ChatGPT-Konto). Für Claude als Option:
Claude Code installieren und `claude` einmal starten/anmelden.

## An Freunde weitergeben

Voraussetzungen beim Empfänger: **Git** und eine Model-CLI, also
**Codex CLI + `codex login`** (Standard) **oder Claude Code** (angemeldet).
Python ist nicht nötig, das bringt uv mit.

```powershell
# Windows
irm https://raw.githubusercontent.com/JeansBraindead/Codex-VOCR/main/install.ps1 | iex
```

```sh
# macOS / Linux
curl -fsSL https://raw.githubusercontent.com/JeansBraindead/Codex-VOCR/main/install.sh | sh
```

Der Installer kann gefahrlos erneut laufen und endet mit einer Zusammenfassung,
was geklappt hat und was fehlt.

- Aktualisieren: `vocr update`
- Deinstallieren: `vocr hosts remove`, dann `uv tool uninstall vocr`

## Quickstart (Shell)

```sh
cd mein-projekt
vocr init                         # Config, Git-Exclude, Repo-Graph, Doctor
vocr vision "Füge einen --json Schalter zu cli.py hinzu"
```

Der Visionär fragt nach, bis sechs Punkte in deinen Worten feststehen:
**Ziel, Arbeitsbereich, Akzeptanzkriterien, Verifikation, Nicht-Ziele,
Ausführungsgrenzen**. Dann plant er, zeigt den Plan und startet nach deiner
Bestätigung die Worker.

Strukturiert geht es ohne einen einzigen Modell-Aufruf für die Klärung:

```sh
vocr vision "Ziel: --json Ausgabe für status. Arbeitsbereich: src/cli.py, tests/
Akzeptanzkriterien: vocr status --json gibt gültiges JSON aus.
Verifikation: python -m pytest -q
Nicht-Ziele: keine neuen Abhängigkeiten. Ausführung: bis review"
```

| Befehl | Zweck |
|---|---|
| `vocr vision "..."` | Einstieg: klären, planen, Worker bis Review |
| `vocr answer "..."` | offene Rückfragen beantworten (nicht-interaktiv) |
| `vocr run [--retry]` | bereite Tasks (erneut) ausführen |
| `vocr status` / `show T1` / `diff T1` | Zustand, Details mit Review, Diff |
| `vocr promote [T1]` | accepted Tasks lokal mergen (mit Bestätigung, kein Push) |
| `vocr abort T1` / `clean` | Task verwerfen / Worktrees aufräumen |
| `vocr cost [sparsam\|default\|max]` | Kostenstufe anzeigen/setzen |
| `vocr usage` | Token-Verbrauch pro Rolle und Task |
| `vocr config [key] [value]` | Einstellungen |
| `vocr doctor` | Git, codex, claude prüfen |
| `vocr hosts install/status/remove` | MCP-Eintrag bei Codex / Claude verwalten |
| `vocr update` | VOCR aktualisieren, Host-Einträge auffrischen |
| `vocr --version` | Version anzeigen |

## In der Codex App / Claude (Plugin)

Nach dem Installer stehen die VOCR-Tools in der Codex App, der Codex CLI,
Claude Code und Claude Desktop bereit (Host-App neu starten). Einfach im Chat:

> Setze mit VOCR in diesem Repo um: ...

Der Host-Agent ist dann der Visionär: Er klärt die sechs Punkte mit dir, ruft
`vocr_vision` auf, zeigt den Plan, startet mit deiner Zustimmung `vocr_run`
(läuft im Hintergrund), meldet den Fortschritt und ruft `vocr_promote` nur nach
deinem ausdrücklichen OK auf. Das VOCR-Gate entscheidet, nicht der Agent.

Wege, VOCR einzutragen:

1. **Empfohlen:** `vocr hosts install` (macht der Installer). Trägt den
   absoluten Pfad von `vocr` ein, funktioniert also auch, wenn die App einen
   anderen `PATH` sieht. Optionen: `--no-codex`, `--no-claude-code`,
   `--no-claude-desktop`; Standard sind alle erkannten Hosts. Jede Änderung
   ist idempotent und legt vorher eine `.vocr-bak`-Sicherung an.
2. **Alternative:** als Plugin aus diesem Repo (es ist zugleich Marketplace,
   siehe [`plugin/vocr/README.md`](plugin/vocr/README.md)), z. B. in Claude Code:
   `/plugin marketplace add JeansBraindead/Codex-VOCR` und
   `/plugin install vocr@vocr`. Das Plugin braucht `vocr` im `PATH`.

   **Entweder** `vocr hosts install` **oder** das Plugin, nicht beides, sonst
   meldet die App zwei VOCR-Server. Auf macOS sehen Apps aus dem Dock
   `~/.local/bin` oft nicht im `PATH`: dort ist `vocr hosts install` der
   sichere Weg, weil er den absoluten Pfad einträgt.

MCP-Tools: `vocr_init`, `vocr_vision`, `vocr_run`, `vocr_status`, `vocr_show`,
`vocr_diff`, `vocr_promote`, `vocr_abort`, `vocr_log`, `vocr_context`
(alle mit `repo_path`).

## Nachträglich in ein bestehendes Projekt einbauen

- **Shell:** `cd projekt && vocr init`. Ist der Ordner noch kein Git-Repo,
  fragt VOCR nach (`vocr init --git --commit` ohne Rückfrage).
- **Plugin:** einfach benutzen; VOCR richtet sich beim ersten Tool-Aufruf im
  Projekt selbst ein. Oder fest ins Projekt eintragen:
  `vocr hosts install --project .` schreibt `.codex/config.toml`, `.mcp.json`
  (Claude Code), die Skills unter `.codex/skills` / `.claude/skills` und einen
  markierten VOCR-Abschnitt in `AGENTS.md`. Entfernen: `vocr hosts remove --project .`
  Hinweis: Die Projektdateien enthalten absolute Pfade dieses Rechners.

## Ablauf

<p align="center"><img src="docs/assets/pipeline.svg" alt="VOCR-Pipeline: Vision, Organize, Code, Review, Promote mit harten Gates zwischen Code und Review" width="820"></p>
<p align="center"><em>Vom Auftrag zum lokalen Merge: Jeder Task muss alle harten Gates und das KI-Review passieren; Promote nur nach deinem OK.</em></p>

Task-Zustände: `planned → running → accepted | needs_changes | blocked →
promoted | aborted`.

## Gates

Ein Task ist nur `accepted`, wenn **alle** harten Gates grün sind **und** das
KI-Review zustimmt:

1. Worker-Exitcode ok und Diff nicht leer.
2. Scope: jede geänderte Datei liegt im Arbeitsbereich (Globs); `.git`,
   `.vocr` usw. sind tabu.
3. Secret-Scan des Diffs (plus `gitleaks`, falls installiert).
4. Checks aus deiner Verifikation (nur Befehle, die du selbst genannt hast).
5. KI-Review (Reviewer `auto` = der jeweils andere Provider, falls installiert).

Promote merged lokal (`--no-ff`, kein Push), nur bei accepted Review, dessen
geprüfter Commit exakt dem Branch-Kopf entspricht, und nur mit deiner
Bestätigung. Hat sich die Basis bewegt, laufen die Checks nach dem Merge erneut.

## Kostenstufe

`vocr cost sparsam|default|max` – der Orchestrator wählt Modell und
Denkaufwand pro Rolle (Planer, Worker, Reviewer):

| Stufe | Verhalten |
|---|---|
| `sparsam` | günstiger Planer, mittlerer Worker und Reviewer; scheitert ein Versuch, geht der Retry eine Stufe hoch |
| `default` | Standard der CLIs (ab Werk) |
| `max` | stärkstes Modell, höchster Denkaufwand überall (was kost die Welt) |

Eigene Vorgaben haben immer Vorrang: `vocr config worker_model sonnet`,
`vocr config reviewer_effort high` usw. `vocr cost` und `vocr doctor` zeigen,
was pro Rolle aktiv ist. Im Plugin: `vocr_run` mit `cost_mode`.

## Isolation und Wissen

<p align="center"><img src="docs/assets/isolation.svg" alt="Orchestrator gegenüber abgeschotteten Rollen: Worker, Reviewer und Planer erhalten nur Vertrag, Graph-Ausschnitt, Werkzeuge und Anweisungen" width="820"></p>
<p align="center"><em>Nur der Orchestrator kennt den Gesamtzustand. Worker, Reviewer und Planer bekommen nur Vertrag, Graph-Ausschnitt, Werkzeuge und Anweisungen.</em></p>

- **Abgeschottete Rollen:** Worker, Planer und Reviewer sind eigene Prozesse ohne
  gemeinsames Gespräch, ohne MCP-Server, ohne Web, ohne Codex-Memories und ohne
  Einträge in deinem Codex-/Claude-Verlauf (`--ephemeral` bzw.
  `--no-session-persistence`). Sie kennen nur Vertrag, Graph-Ausschnitt,
  Werkzeuge und Anweisungen.
- **`vocr config isolation strict`:** Der Worker arbeitet in einem versiegelten
  Workspace: Zieldateien vollständig, Abhängigkeiten nur als Signatur-Gerüst.
  Braucht er mehr, fordert er es an (`context_requests`) und VOCR lädt es
  deterministisch nach (`isolation_expand_rounds`). Checks und Review laufen
  im vollständigen Worktree.
- **Selbstlernen:** VOCR protokolliert jeden Aufruf kompakt in
  `.vocr/sessions/` (gelesene/geänderte Dateien, Treffer des Ausschnitts,
  Abschlussbericht). Überschreitet der Ordner `session_cap_mb`, werden die
  Protokolle promoteter Tasks ausgewertet: benötigte Dateien werden zu
  Kontext-Hinweisen, ein günstiger Aufruf merged neue Erkenntnisse ins
  Projektwissen (neu/präzisiert/verworfen), Wissen über gelöschten Code fällt
  weg, danach werden die Protokolle gelöscht. Manuell: `vocr memory compact`.
<p align="center"><img src="docs/assets/knowledge-loop.svg" alt="Wissenskreislauf: Sitzungsprotokolle werden bei Erreichen der Größengrenze zu Projektwissen und Kontext-Hinweisen destilliert, die bessere Ausschnitte liefern" width="820"></p>
<p align="center"><em>Sitzungsprotokolle → Auswertung ab <code>session_cap_mb</code> → Projektwissen und Kontext-Hinweise → passendere Ausschnitte.</em></p>

- **Kein Aufblähen:** Memory ist gedeckelt, das Ledger fasst abgeschlossene
  Tasks ab 5 MB zusammen, `run.log` rotiert, `vocr status` meldet liegen
  gebliebene Worktrees. `vocr usage` zeigt die Trefferquote der Ausschnitte.

## Token-Sparer

- Worker-Prompt ist für jeden Task und Retry byte-identisch (Prompt-Cache);
  Vertrag und Graph-Ausschnitt hängen dahinter (`prompt_mode inline`), die
  Dateien im Worktree bleiben die Wahrheit (`.vocr/VOCR_TASK.json`,
  `VOCR_TASK.md`, `CONTEXT_PACK.txt`, `scope.json`).
- Worker, Planer und Reviewer laufen isoliert: keine MCP-Server (auch nicht
  VOCR selbst), nur die nötigen Tools.
- Inkrementeller Wissensstand: Reviewtes gilt als fest. Retry-Worker bekommen
  nur die Findings und die betroffenen Dateien; der Reviewer sieht beim
  Re-Review nur seine offenen Findings und das Delta. Bevor ein inkrementelles
  „accepted“ zählt, folgt ein vollständiges Abschluss-Review.
- Baseline-Checks laufen einmal pro Basis-Commit, nicht pro Task.
- Planer und Reviewer antworten mit CLI-erzwungenem JSON-Schema.
- Repo-Graph mit BM25-Ranking und Symbol-Spans: Worker bekommen die relevanten
  Codezeilen statt das Repo zu durchsuchen.
- Projekt-Memory aus akzeptierten Reviews.
- Strukturierte Aufträge (`Ziel: ... Arbeitsbereich: ...`) sparen die
  Klärungs-Aufrufe; ein Abschnitt `Tasks:` spart sogar den Planer.
- Retry bekommt nur destillierte Fehlerausgabe.
- Claim-disjunkte Tasks laufen parallel.

## Benchmark

Lohnt sich die strikte Isolation? Gemessen, nicht angenommen.

<p align="center"><img src="docs/assets/benchmark.svg" alt="Strikt gegenüber normal, normal = 100: Worker-Input 81, Runden 77, Laufzeit 77, ungecachter Input 128, kostengewichteter Input 109" width="820"></p>

Aufbau: VOCRs eigener Code, sieben kleine echte Aufgaben (Funktion ergänzen,
Events zählen, Tokens filtern, neuen Token-Typ schwärzen, Secret-Scan
erweitern, ...), Claude Haiku als Worker und Reviewer, ein Retry, ein Lauf pro
Modus. Verglichen werden die fünf Aufgaben, die beide Modi im ersten Versuch
akzeptiert haben.

| | normal | strict | |
|---|---:|---:|---:|
| Worker-Input-Tokens | 477.244 | 386.977 | −19 % |
| davon ungecacht | 76.450 | 98.079 | +28 % |
| Modell-Runden | 35 | 27 | −23 % |
| Laufzeit | 184 s | 142 s | −23 % |
| Im ersten Versuch akzeptiert | 5/5 | 5/5 | |
| Lesezugriffe außerhalb des Slice | 1 | 0 | |

**Einordnung:** Strikt gibt dem Worker weniger zu lesen und braucht weniger
Runden, bei gleicher Qualität. Aber jeder abgeschottete Arbeitsordner ist neu,
deshalb kommt weniger aus dem Prompt-Cache; nach Cache-Preis gewichtet kostet
strikt etwa 9 % mehr. Darum bleibt `normal` der Standard: `strict` lohnt sich,
wenn Kontextgröße oder Tempo wichtiger sind als Kosten. Ein Lauf, kleine
Stichprobe - die Zahlen zeigen eine Richtung, keine Garantie.

Der Benchmark hat außerdem drei Fehler gefunden, die in dieser Version behoben
sind: Slices konnten die eigentliche Zieldatei verfehlen, ein Worker ohne Shell
meldete „blockiert“ für Arbeit, die VOCR selbst prüft, und das Secret-Gate ließ
einem Worker keinen Weg, ein Test-Token zu schreiben.

## Einstellungen

`vocr config <key> <value>` schreibt `.vocr/config.json`; pro Shell überschreibt
`VOCR_<KEY>` (z. B. `VOCR_WORKERS=2`).

| Key | Standard | Bedeutung |
|---|---|---|
| `provider` | `codex` | Planer + Worker: `codex` oder `claude` |
| `reviewer` | `auto` | `auto` (anderer Provider, falls installiert), `codex`, `claude` |
| `workers` | `0` | parallele Worker, 0 = auto (max. 3) |
| `max_retries` | `2` | automatische Nachbesserungen pro Task |
| `timeout` | `3600` | Sekunden pro Worker-Lauf |
| `check_timeout` | `600` | Sekunden pro Check-Befehl |
| `sandbox` | `workspace-write` | Codex-Sandbox; `danger-full-access` nur bewusst |
| `approve_all` | `false` | VOCR-interne Bestätigungen überspringen (Promote bleibt review-gated) |
| `baseline_checks` | `true` | Checks vorab auf der Basis laufen lassen (bestehende Fehler erkennen) |
| `project_memory` | `true` | Notizen aus akzeptierten Reviews nutzen |
| `context_files` | `12` | Dateien im Context-Pack |
| `context_span_tokens` | `900` | Budget für eingebettete Codezeilen |
| `codex_command` / `claude_command` | leer | expliziter Pfad zur CLI (sonst `PATH`) |
| `codex_model` / `claude_model` | leer | Modell der jeweiligen CLI (sonst deren Standard) |
| `claude_allow_bash` | `false` | Claude-Worker dürfen Bash nutzen |
| `prompt_mode` | `inline` | `inline`: Vertrag + Graph-Slice hinter dem gecachten Worker-Prompt (spart Turns); `files`: Worker liest die Handoff-Dateien selbst |
| `cost_mode` | `default` | Kostenstufe `sparsam` / `default` / `max` (siehe oben) |
| `planner_model` / `worker_model` / `reviewer_model` | leer | Modell pro Rolle (leer = nach Kostenstufe) |
| `planner_effort` / `worker_effort` / `reviewer_effort` | leer | Denkaufwand pro Rolle (`low`/`medium`/`high`/`xhigh`/`max`) |
| `token_budget_factor` | `4.0` | Retries stoppen, wenn ein Task mehr als Faktor × Median-Token verbraucht (`0` = aus) |
| `isolation` | `normal` | `strict`: Worker im versiegelten Stub-Workspace (siehe oben) |
| `isolation_expand_rounds` | `3` | Nachlade-Runden für angeforderten Kontext |
| `session_cap_mb` | `20` | Ab dieser Größe von `.vocr/sessions` auswerten und löschen |
| `load_project_docs` | `true` | Projekt-Konventionen (AGENTS.md/CLAUDE.md) laden; `false` startet Claude-Rollen mit `--setting-sources ""` (wirkt derzeit nur bei Claude) |

## Fehlerbehebung

- **`vocr` nicht gefunden:** neues Terminal öffnen (der Installer hat den
  `PATH` per `uv tool update-shell` erweitert) oder `uv tool dir --bin` zum
  `PATH` hinzufügen.
- **`codex` nicht gefunden / VOCR findet die CLI nicht:** `npm i -g @openai/codex`;
  oder Pfad setzen: `vocr config codex_command "C:\Pfad\zu\codex.cmd"`.
  Python muss nicht im `PATH` sein, uv bringt es mit.
- **Codex nicht angemeldet:** `codex login` (ChatGPT-Konto).
- **Plugin-Tools fehlen in der App:** `vocr hosts status`, dann
  `vocr hosts install` und die App neu starten.
- **Hintergrund-Lauf (Plugin):** Log in `.vocr/run.log`, in der Shell
  `vocr status`. Abgebrochene Läufe räumt der nächste `vocr run` auf.
- **Kein Git-Repo / kein Commit:** `vocr init --git --commit`.

Mehr: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
[docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), [CONTRIBUTING.md](CONTRIBUTING.md).

Lizenz: MIT.
