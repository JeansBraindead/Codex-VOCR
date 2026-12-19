# VOCR Architektur

Ein Python-Paket (`src/vocr`), zwei Eingänge über denselben Kern und dieselben
Gates: die Shell-CLI (`cli.py`) und der MCP-Server (`mcp_server.py`) für die
Codex App/CLI und Claude Code/Desktop.

## Module

| Modul | Aufgabe |
|---|---|
| `models.py` | Pydantic-Modelle: Intake (6 Punkte), Vision, Task, TaskContract, Review, Usage |
| `config.py` | Repo-Root, `Paths`, `Settings` aus `.vocr/config.json` + `VOCR_<KEY>` |
| `ledger.py` | `Ledger`: append-only `.vocr/ledger.jsonl`, Task-Zustand per Replay, Redaction, Lock-Datei |
| `backends.py` | Adapter-Grenze zu den Model-CLIs: `codex exec` (Standard), `claude -p`; Modus write/read; Usage-Parsing |
| `gitops.py` | alle Git-/Worktree-Operationen; VOCR committet die Worker-Änderungen selbst |
| `guards.py` | deterministische Gates: Scope-Globs, Claims/Waves, Secret-Scan (+ gitleaks) |
| `context.py` | Repo-Graph `.vocr/graph.json`, BM25-Ranking, Symbol-Spans, Context-Packs (untrusted) |
| `memory.py` | Projekt-Memory `.vocr/memory.jsonl` aus akzeptierten Reviews |
| `visionary.py` | Visionär (Klärung der 6 Punkte) und Organizer (Plan); Scope-Clamping, Check-Herkunft |
| `runner.py` | Code + Review: Worktree, Handoff-Dateien, Worker, Gates, KI-Review, Retry, Promote, Abort, RunLock |
| `prompts.py` | alle Prompts und Antwort-Schemas; task-unabhängiger Worker-Prompt |
| `project.py` | VOCR in (auch bestehende) Projekte einbauen: `vocr init`, `vocr_init` |
| `ctx.py` | `Ctx`: Paths + Settings + Ledger + Ausgabe-Funktion |
| `cli.py` | Typer-CLI |
| `mcp_server.py` | MCP über stdio (JSON-RPC); `vocr_run` startet einen abgekoppelten `vocr run` |
| `hosts.py` | `vocr hosts`: MCP-Eintrag + Skill bei Codex, Claude Code, Claude Desktop (user/projekt) |
| `skill/SKILL.md` | Skill für Host-Agenten (Kopie in `plugin/vocr/skills/vocr/`) |

## Zustandsmaschine (Task)

```mermaid
stateDiagram-v2
    [*] --> planned
    planned --> running: vocr run
    running --> accepted: Gates ok + Review accepted
    running --> needs_changes: Gate oder Review lehnt ab (nach Retries)
    running --> blocked: Worker-/Infra-Fehler, abgebrochener Lauf
    needs_changes --> running: vocr run --retry
    blocked --> running: vocr run --retry
    accepted --> promoted: vocr promote (+ Bestätigung)
    planned --> aborted: vocr abort
    accepted --> aborted
    needs_changes --> aborted
    blocked --> aborted
```

Abhängige Tasks (`depends_on`) werden erst bereit, wenn ihre Vorgänger
`promoted` sind.

## Datenfluss eines Tasks

1. Worktree `<repo>.vocr-worktrees/<task>-<rand>` auf Branch `vocr/<task>-<rand>` von der Basis.
2. Handoff im Worktree: `.vocr/VOCR_TASK.json` (Vertrag, trusted),
   `.vocr/VOCR_TASK.md` (Lesefassung), `.vocr/CONTEXT_PACK.txt` (untrusted
   Repo-Kontext), `.vocr/scope.json` (Scope-Policy).
3. Worker-Lauf mit immer gleichem Prompt; danach committet VOCR.
4. Gates: Exitcode, nicht-leerer Diff, Scope, Secrets, Checks.
5. KI-Review (read-only). Accepted nur, wenn Gates und Review zustimmen; sonst
   Retry mit destillierter Rückmeldung bis `max_retries`.

## Prozesssicherheit

- **Ein Lauf pro Repo:** `RunLock` (`.vocr/run.pid`); ein zweiter `vocr run`
  oder `vocr_run` wird abgewiesen.
- **Absturzsicher:** Tasks, die ein getöteter Prozess als `running`
  hinterlassen hat, werden beim nächsten Lauf `blocked` und sind retrybar.
- **Ledger:** append-only, Schreibzugriffe per Thread-Lock + Lock-Datei
  serialisiert; Secrets werden vor dem Schreiben maskiert.
- **Exakter Review-Stand:** Promote verlangt, dass der Branch-Kopf genau der
  reviewte Commit ist und der Worktree sauber ist.
- **Atomarer Merge:** `merge --no-ff --no-commit`; bei Konflikt oder roten
  Post-Merge-Checks wird der Merge abgebrochen, das Repo bleibt unverändert.
- **Timeouts:** Worker, Checks, Planer und Reviewer haben Timeouts; bei Ablauf
  wird der Prozessbaum beendet.
- **MCP:** stdout ist ausschließlich Protokollkanal; lange Läufe laufen
  abgekoppelt mit Log in `.vocr/run.log`.
- **Host-Configs:** `vocr hosts` schreibt idempotent, legt `.vocr-bak`-Backups
  an und stellt das Original wieder her, wenn das Ergebnis nicht parst.
