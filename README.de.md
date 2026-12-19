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

**Wohin Tokens gehen.** Ein Modell liest eine Aufgabe nicht einmal: Jede Runde
(Datei lesen, Werkzeug starten, nachdenken, antworten) schickt das ganze
Gespräch erneut. Die Rechnung ist also ungefähr *was eine Rolle lesen muss ×
wie viele Runden sie braucht × wie viele Aufrufe es gibt*. VOCR drückt auf
alle drei Faktoren - und nie, indem eine Prüfung wegfällt.

### Graph, Slices und Globs - einfach erklärt

Stell dir vor, du gibst einer neuen Kollegin ein Projekt mit 60 Dateien und
einen kleinen Auftrag. Du drückst ihr nicht den ganzen Ordner in die Hand,
sondern sagst: „Diese zwei Dateien sind deine, und mit diesen drei reden sie.“
Genau dieser Satz ist der **Graph-Slice**. VOCR schreibt ihn automatisch, in
vier Schritten:

<p align="center"><img src="docs/assets/graph-method.svg" alt="Vier Schritte: Repo als Punkte und Linien kartieren, die Dateien der Aufgabe aufleuchten lassen, Wichtigkeit entlang der Linien fließen lassen, die besten Dateien als Slice ausschneiden - etwa 1.000 statt 126.000 Tokens" width="820"></p>

1. **Das Repo einmal kartieren.** Jede Datei ist ein Punkt. Eine Linie heißt
   „diese Datei benutzt jene“ (Imports und Aufrufe). Die Karte liegt in
   `.vocr/graph.json`; danach werden nur Dateien neu gelesen, deren Inhalt
   sich geändert hat.
2. **Die Aufgabe aufleuchten lassen.** Die Dateien aus dem Scope der Aufgabe
   werden festgepinnt. Dateien, die die Wörter der Aufgabe enthalten, leuchten
   mit auf (Wort-Ranking, BM25).
3. **Wichtigkeit fließen lassen.** Das Licht breitet sich entlang der Linien
   aus (Personalized PageRank): Was die Zieldateien benutzen, leuchtet hell,
   was sie benutzt, ein wenig, weit entfernte Dateien bleiben dunkel. Zentrale
   Dateien können die Zieldatei nicht überstrahlen.
4. **Den Slice ausschneiden.** Die besten Dateien bleiben: Zieldateien mit den
   relevanten Codezeilen (samt Zeilennummern), Nachbarn mit je einer
   Zusammenfassungszeile. Bei VOCRs eigenem Repo sind das **etwa 1.000 statt
   etwa 126.000 Tokens**. Der Slice ist eine Landkarte, kein Käfig: Der Worker
   kann jede nötige Datei trotzdem öffnen (im strikten Modus: anfordern), und
   VOCR protokolliert, wie oft das passiert, um die nächsten Slices besser zu
   machen.

**Globs** sind der Zaun um eine Aufgabe:

<p align="center"><img src="docs/assets/scope-globs.svg" alt="Ein Scope ist ein Zaun aus Pfadmustern: Dateien darin dürfen sich ändern, das Scope-Gate lehnt Änderungen außerhalb ab; ein enger Zaun wird in den Slice gepinnt" width="820"></p>

- Ein Glob ist ein Pfadmuster: `src/vocr/ledger.py` ist eine Datei, `src/**`
  alles unterhalb von `src/`, `*.md` jede Markdown-Datei auf oberster Ebene.
- Der Worker darf nur Dateien innerhalb des Zauns ändern. Danach prüft das
  Scope-Gate jede geänderte Datei, auch Umbenennungen.
- Ein enger Zaun (bis 20 Dateien) wird in den Slice gepinnt: Der Worker
  startet an der richtigen Datei, statt sie zu suchen. Planer und Visionary
  dürfen deinen Scope verengen, nie erweitern.
- Zäune entscheiden auch über Parallelität: Überlappende Aufgaben laufen nie
  gleichzeitig.

Glossar: **Graph** = die Karte der Dateien und wer wen benutzt · **Slice** =
der kleine, aufgabenbezogene Ausschnitt dieser Karte · **Glob** = ein
Pfadmuster · **Seed** = eine Datei, auf die die Aufgabe direkt zeigt ·
**PageRank** = „Wichtigkeit fließt entlang der Linien“, die Idee hinter der
frühen Websuche.

### Daten statt Sätze

Die Rollen reden nie in Sätzen miteinander. Jede Übergabe ist ein kleiner,
typisierter Datensatz, den VOCR prüft, bevor irgendwer danach handelt:

<p align="center"><img src="docs/assets/data-not-prose.svg" alt="Vier Datensätze wandern zwischen den Rollen: Task-Vertrag, Worker-Ergebnis, Review und Ledger-Event - geprüft, Felder entscheiden, nur angehängt" width="820"></p>

- **Vertrag** (`.vocr/VOCR_TASK.json`): Task-ID, Ziel, Scope-Globs,
  Akzeptanzkriterien, die von dir getippten Checks, Nicht-Ziele,
  Retry-Feedback.
- **Worker-Ergebnis** (die Zeile `VOCR_RESULT {...}`): `done`,
  `needs_info` oder `blocked`, dazu offene Fragen und benötigte Dateien.
- **Review** (JSON-Schema, von der CLI erzwungen): `accepted`,
  `needs_changes` oder `blocked`, Findings mit Schwere, Pfad und Zeile, und
  der exakte Commit, der geprüft wurde.
- **Ledger** (`.vocr/ledger.jsonl`): ein Ereignis pro Zeile, wird nur
  angehängt. Der aktuelle Stand ist ein Nachspielen davon, ein Absturz
  verliert also nichts.

Warum das Tokens *und* Fehler spart: Keine Begrüßungen oder Wiederholungen,
die bezahlt werden müssen; eine falsche Form wird abgelehnt statt halb
verstanden; Entscheidungen lesen Felder, nie Sätze (Promote braucht
`decision = accepted` **und** geprüfter Commit = Branch-Spitze); der feste
Worker-Prompt bleibt byte-identisch für den Cache. Freitext gibt es nur in
kurzen Feldern wie `summary`; Menschen bekommen eine Markdown-Kopie
(`VOCR_TASK.md`).

### Wissen kompilieren: schlauer, nicht größer

VOCR lernt aus jeder übernommenen Aufgabe, aber es verdichtet das Gelernte,
statt es zu horten - wie ein guter Entwickler, der ein kurzes Notizbuch führt
statt jeden Chat aufzuheben:

<p align="center"><img src="docs/assets/knowledge-compile.svg" alt="Gemessen: 13 Protokolle mit 26 KB zu 5,7 KB Projektwissen mit festen Obergrenzen verdichtet; jeder Aufruf liest höchstens 3 Notizen" width="820"></p>

- Jeder Modellaufruf hinterlässt ein kompaktes Protokoll (gelesene und
  geänderte Dateien, Zugriffe außerhalb des Slice, Findings, Runden, Tokens)
  in `.vocr/sessions/`.
- Überschreitet der Ordner `session_cap_mb`, kompiliert VOCR ihn: Die
  Dateien, die eine Aufgabe wirklich brauchte, werden zu **Dateihinweisen**,
  die künftige Slices schärfen, und ein günstiger Modellaufruf gleicht die
  neuen Lehren mit dem bisherigen Wissen ab - ergänzen, verfeinern oder
  streichen, Neueres gewinnt. Danach werden die Protokolle gelöscht.
- Gemessen am Benchmark-Repo: 13 Protokolle (26 KB) → 5 Dateihinweise,
  1 neue Notiz, 2 verfeinerte Notizen; 10 Protokolle gelöscht; Projektwissen
  5,7 KB.
- **Es bläht nicht auf, was eine Rolle liest:** Jeder Aufruf bekommt
  höchstens 3 Notizen (≈ 600 Tokens), passend zu seiner Aufgabe ausgewählt -
  egal, wie viel gespeichert ist.
- **Es bläht die Platte nicht auf:** Gleiche Lehre = gleiche ID (keine
  Dubletten); Notizen über Dateien, die es nicht mehr gibt, fliegen raus;
  feste Obergrenzen von 150 Notizen und 300 Dateihinweisen drängen die
  ältesten hinaus; das Ledger wird ab 5 MB verdichtet, `run.log` rotiert bei
  1 MB.
- Nur übernommene Aufgaben lehren; abgebrochene oder veraltete Protokolle
  werden ungelesen gelöscht. Wissen ist untrusted Kontext: Es lenkt Slices
  und Briefings, überstimmt aber nie einen Vertrag oder ein Gate.

### Alle Token-Sparer

**Weniger lesen**
- Graph-Slice statt Repo-Suche (siehe oben); mit `isolation strict` bekommt
  der Worker die Zieldateien vollständig und alle anderen nur als Signaturen.
- Worker, Planer und Reviewer starten abgeschottet: keine MCP-Server (auch
  nicht VOCR selbst), keine Websuche, keine CLI-Memories, kein Sitzungsverlauf,
  nur die nötigen Werkzeuge.
- Inkrementelles Wissen: Reviewte Arbeit gilt als gesetzt. Retry-Worker
  bekommen nur die Findings und die betroffenen Dateien; beim Re-Review sieht
  der Reviewer nur seine offenen Findings und das Delta. Bevor ein
  inkrementelles „accepted“ zählt, läuft ein abschließendes Voll-Review.
- Retries bekommen nur destillierte Fehlerausgaben, keine kompletten Logs.
- Projektwissen aus akzeptierten Reviews, verdichtet und gedeckelt, damit es
  nie zu einem zweiten Repo anwächst.

**Billigere Aufrufe**
- Der Worker-Prompt ist für jeden Task und Retry byte-identisch und kommt
  deshalb aus dem Prompt-Cache; Vertrag und Slice hängen dahinter
  (`prompt_mode inline`). Die Dateien im Worktree bleiben die Quelle der
  Wahrheit (`.vocr/VOCR_TASK.json`, `VOCR_TASK.md`, `CONTEXT_PACK.txt`,
  `scope.json`).
- Kostenstufen nehmen kleinere Modelle und weniger Denkaufwand, wo das reicht
  (`cost_mode sparsam`).

**Weniger Aufrufe und Runden**
- Strukturierte Anfragen (`Ziel: ... Arbeitsbereich: ...`) überspringen die
  Rückfragen; ein `Tasks:`-Abschnitt überspringt sogar den Planer.
- Planer und Reviewer antworten in einem von der CLI erzwungenen JSON-Schema -
  keine „bitte als JSON“-Wiederholungen.
- Baseline-Checks laufen einmal pro Basis-Commit, nicht pro Task.
- Aufgaben mit getrennten Zäunen laufen parallel.
- Retries stoppen, wenn ein Task mehr als `token_budget_factor` × den Median
  der Worker-Tokens verbraucht.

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
