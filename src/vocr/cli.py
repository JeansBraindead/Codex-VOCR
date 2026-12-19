"""VOCR shell interface.

User flow:   vocr init  ->  vocr vision "..."  ->  vocr promote
Everything else is inspection, recovery or debugging.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path
from typing import Optional

import typer

from vocr import __version__, context, gitops, guards, runner, ui, visionary
from vocr.config import SETTING_KEYS, VocrError, load_settings, save_setting, write_settings
from vocr.ctx import Ctx
from vocr.memory import ProjectMemory
from vocr.models import INTAKE_TOPICS, Decision, Intake, Question, TaskStatus, Vision

app = typer.Typer(
    help="VOCR: Vision / Organize / Code / Review. Start mit `vocr vision \"<dein Ziel>\"`.",
    no_args_is_help=True,
    add_completion=False,
    pretty_exceptions_enable=False,
)
memory_app = typer.Typer(help="Projekt-Memory aus akzeptierten Reviews (Debug).", no_args_is_help=True)
app.add_typer(memory_app, name="memory")
hosts_app = typer.Typer(
    help="VOCR als MCP-Server bei Codex / Claude Code / Claude Desktop eintragen.", no_args_is_help=True
)
app.add_typer(hosts_app, name="hosts")


def _print_version(value: bool) -> None:
    if value:
        typer.echo(f"vocr {__version__}")
        raise typer.Exit()


@app.callback()
def _root(
    version: bool = typer.Option(False, "--version", callback=_print_version, is_eager=True, help="Version anzeigen."),
) -> None:
    """VOCR: Vision / Organize / Code / Review."""


def echo(message: str = "", color: str | None = None) -> None:
    typer.secho(message, fg=color)


def interactive() -> bool:
    return sys.stdin.isatty() and sys.stdout.isatty()


def confirm(ctx: Ctx, question: str, *, yes: bool, default: bool = True) -> bool:
    if yes or ctx.settings.approve_all:
        return True
    if not interactive():
        echo(f"{question} -> nicht interaktiv, abgebrochen. Nutze --yes.", "yellow")
        return False
    return typer.confirm(question, default=default)


# --------------------------------------------------------------------------- setup


@app.command()
def init(
    path: Path = typer.Argument(Path("."), help="Projektordner (auch ein bestehendes Projekt)."),
    provider: Optional[str] = typer.Option(None, help="Worker/Planer: codex (Standard) oder claude."),
    git_init: bool = typer.Option(False, "--git", help="Git-Repo anlegen, falls keins existiert."),
    commit: bool = typer.Option(False, "--commit", help="Ersten Commit erstellen, falls das Repo leer ist."),
) -> None:
    """VOCR in ein Projekt einbauen, jederzeit auch nachtraeglich."""
    from vocr.project import init_project, is_git_repo

    ui.banner()
    folder = path.resolve()
    if not is_git_repo(folder) and not git_init and interactive():
        git_init = typer.confirm(f"{folder} ist kein Git-Repo. Jetzt anlegen?", default=True)
        commit = git_init and typer.confirm("Aktuellen Stand als ersten Commit sichern?", default=True)
    if provider and provider not in ("codex", "claude"):
        raise VocrError("--provider muss codex oder claude sein.")
    ctx, notes = init_project(folder, provider=provider, create_git=git_init, initial_commit=commit)
    for note in notes:
        echo(note, "green")
    _doctor(ctx)
    echo('Los geht\'s: vocr vision "<dein Ziel>"', "cyan")


@app.command()
def doctor() -> None:
    """Pruefen, ob Git und die Model-CLIs bereit sind."""
    _doctor(Ctx.load())


def _doctor(ctx: Ctx) -> None:
    from vocr.backends import get_backend, reviewer_backend

    root = ctx.paths.root
    ok = True
    echo(f"VOCR {__version__} | Repo: {root}")
    if not gitops.has_commits(root):
        echo("  [!] Repo hat noch keinen Commit.", "yellow")
        ok = False
    else:
        echo(f"  [ok] Git-Branch: {gitops.current_branch(root)}", "green")
    for name in ("codex", "claude"):
        backend = get_backend(name, ctx.settings)
        role = " (Worker/Planer)" if name == ctx.settings.provider else ""
        if backend.available():
            echo(f"  [ok] {name} gefunden: {getattr(backend, 'executable', None) or shutil.which(name)}{role}", "green")
        else:
            echo(f"  [{'!' if role else '-'}] {name} nicht gefunden{role}", "yellow" if role else None)
            ok = ok and not role
    echo(f"  Reviewer: {reviewer_backend(ctx.settings).name} | Sandbox: {ctx.settings.sandbox} | Kostenstufe: {ctx.settings.cost_mode}")
    for line in _role_lines(ctx.settings):
        echo(line)
    gitleaks = shutil.which("gitleaks")
    echo(f"  [{'ok' if gitleaks else '-'}] gitleaks {'gefunden: ' + gitleaks if gitleaks else 'nicht gefunden (optional)'}", "green" if gitleaks else None)
    if ctx.settings.provider == "codex":
        echo("  Tipp: Login einmalig mit `codex login` (ChatGPT-Konto).")
    if os.name == "nt":
        echo("  Windows: Bricht der Codex-Worker mit Sandbox-Fehlern ab, hilft WSL oder")
        echo("  `vocr config sandbox danger-full-access` (dann ohne Sandbox, nur in vertrauten Repos).")
        if get_backend("claude", ctx.settings).available() and not shutil.which("bash"):
            echo("  [!] Claude Code braucht unter Windows Git Bash (Git for Windows).", "yellow")
    echo("Bereit." if ok else "Noch nicht bereit, siehe [!] oben.", "green" if ok else "yellow")


@app.command("config")
def config_cmd(
    key: Optional[str] = typer.Argument(None),
    value: Optional[str] = typer.Argument(None),
) -> None:
    """Einstellungen anzeigen oder setzen: `vocr config workers 2`."""
    ctx = Ctx.load()
    if key and value is not None:
        save_setting(ctx.paths, key, value)
        echo(f"{key} = {value}", "green")
        return
    data = ctx.settings.model_dump()
    for name in SETTING_KEYS if not key else [key]:
        if name not in data:
            raise VocrError(f"Unbekannter Schluessel '{name}'.")
        echo(f"{name:20} {data[name]}")


COST_LABELS = {
    "sparsam": "sparsam: guenstiger Planer, mittlerer Worker/Reviewer, bei Retry eine Stufe hoeher",
    "default": "default: Standard der CLIs (Codex/Claude entscheiden selbst)",
    "max": "max: staerkstes Modell und hoechster Denkaufwand ueberall (was kost die Welt)",
}


def _role_lines(settings) -> list[str]:
    from vocr.backends import planner_backend, reviewer_backend, worker_backend

    lines = []
    for role, backend in (("Planer", planner_backend(settings)), ("Worker", worker_backend(settings)), ("Reviewer", reviewer_backend(settings))):
        model = getattr(backend, "model_override", None) or "Standard"
        effort = getattr(backend, "effort_override", None) or "Standard"
        lines.append(f"  {role:9} {backend.name:7} Modell: {model:10} Denkaufwand: {effort}")
    return lines


@app.command()
def cost(mode: Optional[str] = typer.Argument(None, help="sparsam | default | max")) -> None:
    """Kostenstufe: der Orchestrator waehlt Modell + Denkaufwand pro Rolle.

    Eigene Vorgaben (`vocr config worker_model ...`, `..._effort`) haben Vorrang.
    """
    ctx = Ctx.load()
    if mode is not None:
        aliases = {"spar": "sparsam", "sparsam": "sparsam", "default": "default", "standard": "default", "max": "max", "maximum": "max"}
        if mode.lower() not in aliases:
            raise VocrError("Stufe: sparsam, default oder max.")
        save_setting(ctx.paths, "cost_mode", aliases[mode.lower()])
        ctx = Ctx.load()
    echo(f"Kostenstufe: {COST_LABELS[ctx.settings.cost_mode]}", "cyan")
    for line in _role_lines(ctx.settings):
        echo(line)
    overrides = [k for k in ("planner_model", "worker_model", "reviewer_model", "planner_effort", "worker_effort", "reviewer_effort", "codex_model", "claude_model") if getattr(ctx.settings, k)]
    if overrides:
        echo(f"  Eigene Vorgaben aktiv: {', '.join(overrides)}", "yellow")


# --------------------------------------------------------------------------- vision


def _ask_questions(questions: list[Question], intake: Intake, transcript: str) -> tuple[Intake, str]:
    """Interactive: a topic answer IS the topic value (no model call needed)."""
    echo("Der Visionaer braucht noch Antworten, bevor er plant:", "yellow")
    data = intake.model_dump()
    for question in questions:
        label = INTAKE_TOPICS[question.topic][0] if question.topic in INTAKE_TOPICS else "Rueckfrage"
        answer = ""
        while not answer.strip():
            answer = typer.prompt(f"[{label}] {question.question}")
        transcript += f"\n\n{label}: {answer.strip()}"
        if question.topic in INTAKE_TOPICS and not data[question.topic].strip():
            data[question.topic] = answer.strip()
    return Intake(**data), transcript


def _print_questions(ctx: Ctx, transcript: str, intake: Intake, questions: list[Question], used_model: bool = False) -> None:
    ctx.ledger.append(
        "clarification_requested",
        {
            "request": transcript,
            "intake": intake.model_dump(),
            "questions": [q.model_dump() for q in questions],
            "used_model": used_model,
        },
    )
    echo("Der Visionaer braucht noch Antworten (es wurde nichts geplant):", "yellow")
    for index, question in enumerate(questions, 1):
        label = INTAKE_TOPICS[question.topic][0] if question.topic in INTAKE_TOPICS else "Rueckfrage"
        echo(f"  {index}. [{label}] {question.question}")
    echo('Antworte mit: vocr answer "Arbeitsbereich: ... Verifikation: ..."')


def _vision_flow(ctx: Ctx, transcript: str, known: Intake | None, *, yes: bool, used_model: bool = False) -> None:
    ui.phase("vision")
    derived: dict[str, str] = {}  # topic -> value the model inferred (not typed by the user)
    for _round in range(5):
        result = visionary.clarify(ctx, transcript, known)
        used_model = used_model or result.used_model
        derived.update({t: getattr(result.intake, t) for t in result.derived})
        if not interactive() and derived:
            # Nobody can confirm inferred values here: they go back as questions, never into a plan.
            intake = result.intake.model_copy(update={t: "" for t in derived})
            questions = [
                Question(topic=t, question=f"{INTAKE_TOPICS[t][1]} (Vorschlag des Visionaers: {v})")
                for t, v in derived.items()
            ] + [q for q in result.questions if q.topic not in derived]
            _print_questions(ctx, transcript, intake, questions, used_model)
            raise typer.Exit(2)
        if result.ready:
            break
        if not interactive():
            _print_questions(ctx, transcript, result.intake, result.questions, used_model)
            raise typer.Exit(2)
        known, transcript = _ask_questions(result.questions, result.intake, transcript)
        derived = {t: v for t, v in derived.items() if getattr(known, t) == v}
        if not known.missing():
            # Every topic now carries the user's own words; extra model questions were answered too.
            result = visionary.Clarification(intake=known)
            break
    else:
        raise VocrError("Zu viele Rueckfrage-Runden. Formuliere den Auftrag bitte neu und strukturierter.")

    vision = Vision(request=transcript, intake=result.intake)
    _show_intake(vision.intake, derived)
    # Inferred values always need a human yes, even with --yes / approve_all.
    if not confirm(ctx, "Stimmt diese Vision?", yes=yes and not derived):
        ctx.ledger.append("clarification_closed", {"reason": "user rejected vision"})
        if not interactive() and not ctx.settings.approve_all:
            echo("Nicht bestaetigt (keine interaktive Shell). Bestaetigen mit --yes, abgeleitete Felder vorher selbst angeben.", "yellow")
            raise typer.Exit(code=2)
        echo("Verworfen. Starte neu mit `vocr vision`.", "yellow")
        return
    ctx.ledger.append("vision_created", vision)

    ui.phase("organize")
    with ui.spinner("Organizer plant", persist=False):
        context.refresh_graph(ctx.paths)
        plan = visionary.make_plan(ctx, vision, use_planner=used_model)
    if plan.questions:
        _print_questions(ctx, transcript, vision.intake, plan.questions, used_model)
        raise typer.Exit(2)
    _show_plan(ctx, plan)
    if plan.unconfirmed_checks:
        echo("Achtung: Diese Checks hat der Planer formuliert, nicht du:", "yellow")
        for check in plan.unconfirmed_checks:
            echo(f"  - {check}")
        if not confirm(ctx, "Diese Befehle ausfuehren lassen?", yes=False, default=False):
            visionary.drop_checks(plan, plan.unconfirmed_checks)
            echo("Nicht bestaetigte Checks entfernt.", "yellow")
    stored = visionary.commit_plan(ctx, plan.tasks)
    waits = [f"{t.id} wartet auf {', '.join(d for d in t.depends_on if d not in {x.id for x in stored})}" for t in stored if any(d not in {x.id for x in stored} for d in t.depends_on)]
    for line in waits:
        echo(f"  {line} (ueberlappender offener Task, erst promoten)", "yellow")

    if not vision.intake.run_allowed():
        echo("Ausfuehrungsgrenze: nur planen. Starte die Worker spaeter mit `vocr run`.", "yellow")
        return
    echo(runner.parallel_hint(ctx, ctx.ledger.tasks()))
    if not confirm(ctx, "Worker jetzt starten?", yes=yes):
        echo("Geplant, nicht gestartet. Spaeter: `vocr run`.")
        return
    with runner.RunLock(ctx):
        _run_and_report(ctx, runner.select_runnable(ctx, None, retry=False), None)


@app.command()
def vision(
    request: Optional[str] = typer.Argument(None, help="Dein Auftrag. Leer = interaktive Eingabe."),
    go: bool = typer.Option(False, "--go", help="Ausfuehrungsgrenze 'bis review' setzen."),
    plan_only: bool = typer.Option(False, "--plan-only", help="Ausfuehrungsgrenze 'nur planen' setzen."),
    yes: bool = typer.Option(False, "--yes", "-y", help="Bestaetigungen ueberspringen (Promote bleibt review-gated)."),
) -> None:
    """Der Einstieg: Ziel klaeren, planen, Worker bis zum Review laufen lassen."""
    ctx = Ctx.load()
    ui.banner()
    if not request:
        if not interactive():
            raise VocrError('Bitte Auftrag angeben: vocr vision "..."')
        request = typer.prompt("Was soll VOCR umsetzen?")
    known = Intake(bounds="bis review" if go else ("nur planen" if plan_only else ""))
    _vision_flow(ctx, request.strip(), known, yes=yes)


app.command("ask", hidden=True)(vision)


@app.command()
def answer(
    text: str = typer.Argument(..., help="Antworten auf die offenen Rueckfragen."),
    yes: bool = typer.Option(False, "--yes", "-y"),
) -> None:
    """Offene Rueckfragen des Visionaers beantworten (nicht-interaktive Shells)."""
    ctx = Ctx.load()
    pending = ctx.ledger.open_clarification()
    if not pending:
        raise VocrError('Keine offenen Rueckfragen. Starte mit `vocr vision "..."`.')
    known = Intake(**pending.get("intake", {}))
    questions = pending.get("questions", [])
    # A bare answer is only unambiguous when exactly one topic question is open.
    if len(questions) == 1 and questions[0]["topic"] in known.missing() and not visionary.parse_sections(text):
        known = known.merged(Intake(**{questions[0]["topic"]: text}))
    _vision_flow(
        ctx,
        f"{pending['request']}\n\nAntwort: {text.strip()}",
        known,
        yes=yes,
        used_model=bool(pending.get("used_model")),
    )


def _show_intake(intake: Intake, derived: dict[str, str] | None = None) -> None:
    lines = []
    for key, (label, _) in INTAKE_TOPICS.items():
        mark = "  <- abgeleitet, bitte pruefen" if derived and key in derived else ""
        lines.append(f"{label:20} {getattr(intake, key)}{mark}")
    ui.box("Vision", lines)


def _show_plan(ctx: Ctx, plan: visionary.Plan) -> None:
    lines: list[str] = []
    for task in plan.tasks:
        deps = f"  (nach {', '.join(task.depends_on)})" if task.depends_on else ""
        lines += [f"{task.id}  {task.title}{deps}", f"    Scope:  {', '.join(task.scope)}", f"    Checks: {', '.join(task.checks) or '(keine)'}"]
    ui.box(f"Plan: {len(plan.tasks)} Task(s)", lines)


# --------------------------------------------------------------------------- run / review


def _run_and_report(ctx: Ctx, tasks: list, workers: Optional[int]) -> None:
    if not tasks:
        echo("Nichts zu tun. " + runner.parallel_hint(ctx, ctx.ledger.tasks()), "yellow")
        return
    ui.phase("code")
    results = runner.run_many(ctx, tasks, workers)
    ui.phase("review")
    accepted = [t.id for t in results if t.status == TaskStatus.accepted]
    ui.task_table([(t.id, t.status.value, t.title) for t in results])
    if accepted:
        echo(f"Pruefen: vocr diff {accepted[0]}   Uebernehmen: vocr promote {' '.join(accepted)}", "green")
    if any(t.status in {TaskStatus.needs_changes, TaskStatus.blocked} for t in results):
        echo("Details: vocr show <task>   Nochmal versuchen: vocr run --retry", "yellow")
    _housekeeping(ctx)


def _housekeeping(ctx: Ctx) -> None:
    """Cheap size checks; distill/compact only when a cap is exceeded."""
    from vocr import sessions

    try:
        summary = sessions.compact(ctx)
        if summary:
            echo(
                f"Wissen aktualisiert: {summary['added']} neu, {summary['updated']} praezisiert, "
                f"{summary['removed'] + summary['stale_notes']} verworfen, {summary['sessions_deleted']} Protokolle geloescht.",
                "cyan",
            )
        if ctx.ledger.compact_if_large():
            echo("Ledger verdichtet (abgeschlossene Tasks zusammengefasst).", "cyan")
    except Exception as exc:  # noqa: BLE001 - housekeeping never fails a command
        echo(f"Aufraeumen uebersprungen: {exc}", "yellow")


@app.command()
def run(
    task_ids: Optional[list[str]] = typer.Argument(None, help="Bestimmte Tasks; leer = alle bereiten."),
    retry: bool = typer.Option(False, "--retry", help="Auch needs_changes/blocked Tasks erneut versuchen."),
    workers: Optional[int] = typer.Option(None, "--workers", "-w", min=1, max=8),
) -> None:
    """Bereite Tasks ausfuehren: Worker -> Checks -> Review -> Retry."""
    ctx = Ctx.load()
    visionary.require_backend(ctx)
    with runner.RunLock(ctx):
        stale = runner.recover_stale(ctx)
        tasks = runner.select_runnable(ctx, task_ids, retry)
        if stale:
            echo(f"Abgebrochene Laeufe gefunden, werden fortgesetzt: {', '.join(stale)}", "yellow")
            if not task_ids:  # resume only what crashed, not tasks the user gave up on
                known = {t.id for t in tasks}
                tasks += [t for t in runner.select_runnable(ctx, stale, True) if t.id not in known]
        _run_and_report(ctx, tasks, workers)


@app.command()
def status() -> None:
    """Alle Tasks und ihr Zustand."""
    ctx = Ctx.load()
    tasks = ctx.ledger.tasks()
    pending = ctx.ledger.open_clarification()
    if pending:
        echo('Offene Rueckfragen des Visionaers -> vocr answer "..."', "yellow")
    if not tasks:
        echo('Noch keine Tasks. Starte mit: vocr vision "..."')
        return
    ui.banner(compact=True)
    run_active = runner.active_run_pid(ctx) is not None
    ui.task_table([(t.id, runner.shown_status(t, run_active), t.title) for t in tasks])
    if any(runner.shown_status(t, run_active) == "abgebrochen" for t in tasks):
        echo("  Abgebrochene Laeufe setzt `vocr run` fort.", "yellow")
    from vocr.models import utc_now

    idle = [
        t.id for t in tasks
        if t.status in {TaskStatus.needs_changes, TaskStatus.blocked} and (utc_now() - t.updated_at).days >= 7
    ]
    if idle:
        echo(f"  Seit ueber 7 Tagen liegen: {', '.join(idle)} (Worktree belegt Platz) -> `vocr run --retry` oder `vocr abort <id>`", "yellow")
    by_id = {t.id: t for t in tasks}
    for task in tasks:
        dead = [d for d in task.depends_on if d in by_id and by_id[d].status == TaskStatus.aborted]
        if task.status == TaskStatus.planned and dead:
            echo(f"      wartet auf abgebrochene Tasks {', '.join(dead)} -> `vocr abort {task.id}` oder neu planen", "red")
    echo("")
    pid = runner.active_run_pid(ctx)
    if pid:
        echo(f"Ein `vocr run` laeuft gerade (PID {pid}). Log: {ctx.paths.run_log}", "cyan")
    echo(runner.parallel_hint(ctx, tasks))


@app.command()
def show(task_id: str) -> None:
    """Task-Details inklusive letztem Review."""
    ctx = Ctx.load()
    task = ctx.ledger.task(task_id)
    echo(f"{task.id}: {task.title} [{task.status.value}]", "cyan")
    echo(f"  Scope:    {', '.join(task.scope)}")
    echo(f"  Checks:   {', '.join(task.checks) or '(keine)'}")
    echo(f"  Kriterien: {'; '.join(task.acceptance) or '(keine)'}")
    echo(f"  Branch:   {task.branch or '-'}   Versuche: {task.attempts}")
    echo(f"  Worktree: {task.worktree or '-'}")
    last = ctx.ledger.last_review(task.id)
    if not last:
        return
    echo(f"Letztes Review (Versuch {last.attempt}, {last.reviewer or 'gates'}): {last.decision.value}", "cyan")
    echo(f"  {last.summary}")
    for issue in last.gate_issues:
        echo(f"  [gate] {issue}", "yellow")
    for question in last.questions:
        echo(f"  [frage] {question}", "yellow")
    for finding in last.findings:
        where = f"{finding.path}:{finding.line or ''}" if finding.path else ""
        echo(f"  [{finding.severity}] {where} {finding.body}")
    for check in last.checks:
        echo(f"  check {check.status:7} {check.command}")


@app.command()
def diff(task_id: str, stat: bool = typer.Option(False, "--stat")) -> None:
    """Diff eines Tasks gegen seine Basis."""
    ctx = Ctx.load()
    task = ctx.ledger.task(task_id)
    if not task.worktree or not task.base_ref or not Path(task.worktree).exists():
        raise VocrError(f"{task.id} hat keinen aktiven Worktree.")
    typer.echo(gitops.diff(Path(task.worktree), task.base_ref, stat=stat) or "(kein Diff)")


@app.command()
def promote(
    task_ids: Optional[list[str]] = typer.Argument(None, help="Tasks; leer = alle accepted."),
    yes: bool = typer.Option(False, "--yes", "-y"),
) -> None:
    """Accepted Tasks in deinen Branch mergen (lokal, kein Push)."""
    ctx = Ctx.load()
    tasks = [ctx.ledger.task(t) for t in task_ids] if task_ids else [t for t in ctx.ledger.tasks() if t.status == TaskStatus.accepted]
    if not tasks:
        echo("Keine accepted Tasks.", "yellow")
        return
    for task in tasks:
        runner.promote_check(ctx, task)
        assert task.worktree and task.base_ref
        echo(f"{task.id}: {task.title}", "cyan")
        typer.echo(gitops.diff(Path(task.worktree), task.base_ref, stat=True))
        if not confirm(ctx, f"{task.id} nach '{task.base_branch}' mergen?", yes=yes, default=False):
            echo("Uebersprungen.", "yellow")
            continue
        sha = runner.promote(ctx, task)
        ui.celebrate(f"{task.id} promotet ({sha[:8]})")
    _housekeeping(ctx)
    nxt = guards.ready_tasks(ctx.ledger.tasks())
    if nxt:
        echo(f"Jetzt bereit: {', '.join(t.id for t in nxt)} -> vocr run", "cyan")


@app.command()
def abort(task_id: str, yes: bool = typer.Option(False, "--yes", "-y")) -> None:
    """Task verwerfen, Worktree und Branch loeschen."""
    ctx = Ctx.load()
    task = ctx.ledger.task(task_id)
    if confirm(ctx, f"{task.id} verwerfen (Branch wird geloescht)?", yes=yes, default=False):
        runner.abort(ctx, task)
        echo(f"{task.id} verworfen.", "yellow")


@app.command()
def clean() -> None:
    """Worktrees erledigter Tasks und verwaiste Ordner entfernen."""
    removed = runner.clean(Ctx.load())
    echo(f"{len(removed)} Worktree(s) entfernt." if removed else "Nichts aufzuraeumen.")


@app.command()
def usage() -> None:
    """Token-Verbrauch pro Rolle und Task."""
    ctx = Ctx.load()
    events = ctx.ledger.usage_events()
    if not events:
        echo("Noch kein Verbrauch erfasst.")
        return
    totals: dict[str, list[float]] = {}
    for event in events:
        u = event["usage"]
        key = f"{event['role']:8} {event.get('task_id') or '-':5} {event['backend']}"
        row = totals.setdefault(key, [0, 0, 0, 0.0, 0])
        row[0] += u.get("input_tokens", 0)
        row[1] += u.get("cached_input_tokens", 0)
        row[2] += u.get("output_tokens", 0)
        row[3] += u.get("cost_usd") or 0.0
        row[4] += 1 if u.get("estimated") else 0
    echo(f"{'Rolle    Task  Backend':30} {'Input':>10} {'Cached':>10} {'Output':>10}")
    for key, (inp, cached, out, cost, est) in totals.items():
        mark = " ~geschaetzt" if est else ""
        cost_text = f"  ${cost:.3f}" if cost else ""
        echo(f"{key:30} {int(inp):>10} {int(cached):>10} {int(out):>10}{cost_text}{mark}")
    from vocr import sessions

    stats = sessions.slice_stats(ctx.paths)
    if stats["hit_rate"] is not None:
        echo(
            f"Graph-Slices: {stats['hit_rate']:.0%} der Worker-Lesezugriffe lagen im Ausschnitt "
            f"({stats['outside_slice']} von {stats['worker_reads']} ausserhalb)."
        )


# --------------------------------------------------------------------------- debug


@app.command(hidden=True)
def graph() -> None:
    """(Debug) Repo-Graph neu aufbauen."""
    built = context.refresh_graph(Ctx.load().paths)
    echo(f"{len(built.nodes)} Dateien, {len(built.edges)} Import-Kanten.")


@app.command("context", hidden=True)
def context_cmd(query: str, files: int = typer.Option(12, "--files")) -> None:
    """(Debug) Context-Pack fuer eine Suchanfrage anzeigen."""
    ctx = Ctx.load()
    typer.echo(context.build_context_pack(ctx.paths, context.infer_query(query), files=files))


@memory_app.command("list")
def memory_list() -> None:
    for entry in ProjectMemory(Ctx.load().paths.memory).notes():
        echo(f"{entry.id}  [{entry.kind}] {entry.text}  ({entry.task_id})")


@memory_app.command("compact")
def memory_compact() -> None:
    """Protokolle abgeschlossener Tasks jetzt auswerten, ins Wissen mergen, loeschen."""
    from vocr import sessions

    summary = sessions.compact(Ctx.load(), force=True)
    echo(str(summary) if summary else "Keine Protokolle vorhanden.")


@memory_app.command("prune")
def memory_prune(entry_id: str) -> None:
    if not ProjectMemory(Ctx.load().paths.memory).prune(entry_id):
        raise VocrError(f"Eintrag {entry_id} nicht gefunden.")
    echo("Entfernt.", "green")


# --------------------------------------------------------------------------- hosts

_CODEX_OPT = typer.Option(None, "--codex/--no-codex", help="Codex App + CLI (Standard: falls erkannt).")
_CLAUDE_CODE_OPT = typer.Option(None, "--claude-code/--no-claude-code", help="Claude Code (Standard: falls erkannt).")
_DESKTOP_OPT = typer.Option(None, "--claude-desktop/--no-claude-desktop", help="Claude Desktop (Standard: falls erkannt).")
_PROJECT_OPT = typer.Option(None, "--project", help="Projekt-Scope: nur in diesem Projektordner eintragen.")


def _hosts_env_and_selection(project, codex, claude_code, claude_desktop):
    from vocr import hosts

    env = hosts.HostEnv.for_project(project) if project else hosts.HostEnv.detect()
    selected = hosts.select_hosts(env, {"codex": codex, "claude_code": claude_code, "claude_desktop": claude_desktop})
    return hosts, env, selected


def _print_host_results(results, labels) -> bool:
    ok = True
    for result in results:
        label = labels.get(result.host, "Projekt")
        echo(f"  [{'ok' if result.ok else '!'}] {label:18} {result.message}", "green" if result.ok else "yellow")
        ok = ok and result.ok
    return ok


@hosts_app.command("install")
def hosts_install(
    codex: Optional[bool] = _CODEX_OPT,
    claude_code: Optional[bool] = _CLAUDE_CODE_OPT,
    claude_desktop: Optional[bool] = _DESKTOP_OPT,
    project: Optional[Path] = _PROJECT_OPT,
) -> None:
    """MCP-Server + Skill eintragen (idempotent, mit Backup)."""
    hosts, env, selected = _hosts_env_and_selection(project, codex, claude_code, claude_desktop)
    if not selected:
        echo("Kein Host gefunden. Installiere Codex (`npm i -g @openai/codex`) oder Claude Code, "
             "oder waehle explizit z. B. --codex.", "yellow")
        raise typer.Exit(1)
    command, args = env.server_command()
    echo(f"VOCR-MCP-Server: {command} {' '.join(args)}" + (f"  (Projekt {env.project})" if env.project else ""))
    if not _print_host_results(hosts.install(env, selected), hosts.HOST_LABELS):
        raise typer.Exit(1)
    echo("Fertig. Host-App neu starten, damit die VOCR-Tools erscheinen.", "green")


@hosts_app.command("remove")
def hosts_remove(
    codex: Optional[bool] = _CODEX_OPT,
    claude_code: Optional[bool] = _CLAUDE_CODE_OPT,
    claude_desktop: Optional[bool] = _DESKTOP_OPT,
    project: Optional[Path] = _PROJECT_OPT,
) -> None:
    """MCP-Eintraege + Skill wieder entfernen."""
    hosts, env, selected = _hosts_env_and_selection(project, codex, claude_code, claude_desktop)
    if not _print_host_results(hosts.remove(env, selected), hosts.HOST_LABELS):
        raise typer.Exit(1)


@hosts_app.command("status")
def hosts_status(project: Optional[Path] = _PROJECT_OPT) -> None:
    """Zeigen, wo VOCR eingetragen ist."""
    from vocr import hosts

    env = hosts.HostEnv.for_project(project) if project else hosts.HostEnv.detect()
    _print_host_results(hosts.status(env), hosts.HOST_LABELS)


@app.command()
def update(ref: str = typer.Option("main", "--ref", envvar="VOCR_REF", help="Branch/Tag fuer die Neuinstallation.")) -> None:
    """VOCR aktualisieren und Host-Eintraege (MCP, Skill) auffrischen."""
    import os
    import subprocess
    import tempfile

    from vocr import hosts

    uv = hosts.uv_tool_install()
    if not uv:
        echo(f"VOCR {__version__} laeuft nicht aus einer `uv tool`-Installation (z. B. Dev-Checkout).", "yellow")
        echo("  Dev-Checkout:  git pull  und  pip install -e .[dev]")
        echo("  Oder neu installieren mit dem Installer (siehe README), danach `vocr update`.")
        return
    env = hosts.HostEnv.detect()
    registered = hosts.registered_hosts(env)
    vocr_exe, _ = hosts.resolve_launcher()
    commands = hosts.update_commands(uv, vocr_exe, registered, ref)
    echo(f"VOCR {__version__}: Update ueber uv. Hosts auffrischen: {', '.join(registered) or '(keine)'}", "cyan")
    if os.name == "nt":
        # Windows locks the running vocr.exe; finish the update in a new window after we exit.
        script = Path(tempfile.gettempdir()) / "vocr-update.cmd"
        script.write_text(hosts.windows_update_script(commands), encoding="utf-8")
        subprocess.Popen(
            ["cmd", "/c", str(script)],
            creationflags=subprocess.CREATE_NEW_CONSOLE,  # type: ignore[attr-defined]
            close_fds=True,
        )
        echo("Update laeuft in einem neuen Fenster weiter.", "green")
        return
    upgrade, fallback, refresh = commands
    if subprocess.run(upgrade, check=False).returncode != 0:
        echo("`uv tool upgrade` ging nicht, installiere neu ...", "yellow")
        if subprocess.run(fallback, check=False).returncode != 0:
            raise VocrError("Update fehlgeschlagen (siehe oben). Laufen Codex-App/Claude mit VOCR-Plugin, erst schliessen.")
    if refresh and subprocess.run(refresh, check=False).returncode != 0:
        echo("Host-Eintraege nicht vollstaendig aufgefrischt: `vocr hosts install`.", "yellow")
    echo("Update fertig.", "green")


@app.command("serve-mcp", hidden=True)
def serve_mcp() -> None:
    """(Debug) Read-only MCP-Server ueber stdio."""
    from vocr.mcp_server import serve

    try:
        default = Ctx.load()
    except VocrError:
        default = None  # plugin hosts may start us outside a repo; tools then need repo_path
    serve(default)


@app.command(hidden=True)
def version() -> None:
    echo(__version__)


def main() -> None:
    for stream in (sys.stdout, sys.stderr):
        try:  # model text may contain characters the console code page cannot show
            stream.reconfigure(errors="replace")  # type: ignore[attr-defined]
        except (AttributeError, ValueError):
            pass
    try:
        app()
    except VocrError as exc:
        typer.secho(f"Fehler: {exc}", fg="red", err=True)
        raise SystemExit(1)
    except KeyboardInterrupt:
        typer.secho("\nAbgebrochen. Laufende Tasks werden beim naechsten `vocr run` aufgeraeumt.", fg="yellow", err=True)
        raise SystemExit(130)


if __name__ == "__main__":
    main()
