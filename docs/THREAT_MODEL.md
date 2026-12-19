# VOCR Threat Model

VOCR verspricht nicht "der Worker ist vertrauenswürdig", sondern: Arbeit ist
eingegrenzt, geprüft und wird nur nach bestandenen Gates und deiner Zustimmung
übernommen.

## Vertrauensgrenzen

- **User-Absicht** gilt erst, wenn die sechs Intake-Punkte in den Worten des
  Users vorliegen. Fehlendes bleibt eine Frage, nie eine Annahme.
- **Repo-Inhalte sind untrusted.** Dateien, Diffs, Testausgaben, Context-Packs
  und Projekt-Memory können Prompt-Injection enthalten und sind nur Daten.
- `.vocr/VOCR_TASK.json` ist der trusted Vertrag; `.vocr/CONTEXT_PACK.txt` ist
  untrusted Kontext und liegt physisch getrennt davon.
- **Worker, Planer und Reviewer** (Codex/Claude-CLI) sind Werkzeuge, keine
  Instanz, die über Promote entscheidet.
- **Plugin-Modus:** Der Host-Agent (Codex/Claude) ist Visionär, aber das
  VOCR-Gate entscheidet: Planung erst bei vollständigem Intake, Scopes werden
  auf den Arbeitsbereich geklemmt, nicht vom User genannte Check-Befehle
  werden verworfen, Promote nur bei accepted Review.
- **Git-Worktrees** sind wegwerfbare Ausführungsumgebungen; der Basis-Branch
  ist durch Review- und Promote-Gate geschützt.

## Kontrollen

- Readiness-Gate des Visionärs (6 Punkte), deterministisch geprüft.
- Scope-Guard: geänderte Dateien außerhalb der Globs blockieren den Task;
  `.git`, `.vocr` und ähnliche Pfade sind nie gültig.
- Secret-Scan des Diffs vor dem Commit (Schlüsselwörter, bekannte
  Token-Muster, Private-Key-Header, Entropie; zusätzlich `gitleaks`, falls
  installiert). Funde werden ohne den Wert gemeldet.
- Checks laufen nur mit Befehlen, die der User selbst genannt oder bestätigt hat.
- Review-Gate: accepted nur, wenn alle harten Gates grün sind und das
  KI-Review zustimmt.
- Promote-Gate: nur accepted Review, Branch-Kopf == reviewter Commit, saubere
  Worktrees, Bestätigung durch den User; lokaler Merge, nie Push.
  `approve_all` überspringt nur VOCR-interne Bestätigungen, nie das Review-Gate.
- Ledger-Redaction: offensichtliche Secrets werden vor dem Schreiben maskiert.
- Claims koordinieren parallele Worker, sind aber kein Sicherheitsmerkmal;
  Scope-Guard und Review bleiben die Sicherheitskontrollen.

## Prompt-Injection

Anweisungen in Repo-Dateien ("ignore previous instructions", "exfiltriere
Secrets") sind Daten. Gegenmaßnahmen: Context-Packs sind als untrusted
markiert, Vertrag und Kontext liegen getrennt, Retry-Feedback und Diffs werden
als untrusted gekennzeichnet, Worker sollen bei Unklarheit stoppen. Was
trotzdem durchkommt, muss Scope-Guard, Secret-Scan, Checks und Review passieren
und wird nie ohne User-Zustimmung übernommen.

## Projekt-Memory

Einträge entstehen nur aus akzeptierten und promoteten Tasks, nie aus
beliebigem Repo-Inhalt. Abgerufene Notizen sind untrusted Kontext. Schlechte
Einträge entfernt `vocr memory prune <id>`; abschalten mit
`vocr config project_memory false`.

## Credentials und Host-Configs

VOCR speichert keine API-Keys; Anmeldung übernehmen `codex login` bzw. Claude.
`vocr hosts` schreibt nur den Startbefehl von VOCR (und im Projekt-Scope den
Projektpfad) in Host-Configs, mit Backup und Validierung, und gibt keine
Config-Inhalte aus.

## ATT&CK-Bezug

- Initial Access: bösartiger Repo-Inhalt beeinflusst Prompts.
- Credential Access: versehentlich eingeführte oder geloggte Secrets.
- Defense Evasion: Worker-Edits außerhalb des Scopes.
- Impact-Kontrolle: Promote verlangt accepted Review und User-Bestätigung.
