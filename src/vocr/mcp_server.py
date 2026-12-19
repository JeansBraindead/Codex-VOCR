"""MCP server (stdio, JSON-RPC 2.0): the plugin entry point for the Codex app
and Claude (Code / Desktop). Same core and same gates as the CLI.

Plugin mode differences:
- The host agent (Codex / Claude) is the Visionary in chat. It passes the six
  intake fields; VOCR's deterministic gate refuses to plan while any is missing.
- The host may propose tasks; VOCR clamps scopes to the Arbeitsbereich and
  drops check commands the user did not state.
- Worker runs take minutes to hours, longer than any MCP tool timeout, so
  `vocr_run` starts a detached `vocr run` and returns at once; poll `vocr_status`.
- stdout is the protocol channel: nothing else may ever be printed to it.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

from vocr import __version__, context, gitops, guards, project, runner, visionary
from vocr.config import VocrError
from vocr.ctx import Ctx
from vocr.models import INTAKE_TOPICS, Intake, TaskStatus, Vision
from vocr.prompts import PlannedTask

PROTOCOL_VERSION = "2025-11-25"
SUPPORTED_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26", "2024-11-05")

# Server-level guidance the host loads at startup (Codex: keep the first 512
# chars self-contained; Claude Code caps at 4096). Mirrors the skill's core rules.
INSTRUCTIONS = (
    "VOCR runs coding work through gates: you are the Visionary, VOCR decides. "
    "1) Call vocr_vision with the user's request; if it returns questions, ask the user exactly those and "
    "pass the answers back - never invent goal, scope, acceptance, checks, non-goals or bounds. "
    "2) vocr_run starts a detached background run; poll vocr_status (wait_seconds ~50) until no task is running. "
    "3) Show the diff and review, then call vocr_promote only after the user explicitly confirms. "
    "Promote is a local merge of the exact reviewed commit, never a push."
)

_READ_ONLY = {"readOnlyHint": True, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False}
_ANNOTATIONS = {
    "vocr_init": {"title": "VOCR einrichten", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": True, "openWorldHint": False},
    "vocr_vision": {"title": "Auftrag klaeren und planen", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    "vocr_run": {"title": "Worker starten", "readOnlyHint": False, "destructiveHint": False, "idempotentHint": False, "openWorldHint": True},
    "vocr_status": {"title": "Status", **_READ_ONLY},
    "vocr_show": {"title": "Task-Details", **_READ_ONLY},
    "vocr_diff": {"title": "Diff", **_READ_ONLY},
    "vocr_promote": {"title": "Promote (lokaler Merge)", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": False, "openWorldHint": False},
    "vocr_abort": {"title": "Task verwerfen", "readOnlyHint": False, "destructiveHint": True, "idempotentHint": True, "openWorldHint": False},
    "vocr_log": {"title": "Lauf-Log", **_READ_ONLY},
    "vocr_context": {"title": "Repo-Kontext", **_READ_ONLY},
}
DIFF_LIMIT = 40_000

_REPO = {"repo_path": {"type": "string", "description": "Absoluter Pfad zum Projekt (Git-Repo) des Users."}}
_TASK = {"task_id": {"type": "string", "description": "Task-ID, z. B. T1."}}


def _schema(props: dict, required: list[str]) -> dict:
    return {"type": "object", "properties": props, "required": required, "additionalProperties": False}


_INTAKE_PROPS = {
    key: {"type": "string", "description": f"{label}: nur was der User selbst gesagt hat, sonst leer lassen."}
    for key, (label, _) in INTAKE_TOPICS.items()
}
_TASK_ITEM = {
    "type": "object",
    "properties": {
        "title": {"type": "string"},
        "summary": {"type": "string"},
        "scope": {"type": "array", "items": {"type": "string"}},
        "acceptance": {"type": "array", "items": {"type": "string"}},
        "checks": {"type": "array", "items": {"type": "string"}},
        "depends_on": {"type": "array", "items": {"type": "integer"}},
        "context_query": {"type": "string"},
    },
    "required": ["title", "scope"],
}

TOOLS: list[dict] = [
    {
        "name": "vocr_init",
        "description": (
            "VOCR in ein (auch bestehendes) Projekt einbauen. Normalerweise unnoetig: andere Tools richten "
            "VOCR automatisch ein. create_git/initial_commit nur mit Zustimmung des Users."
        ),
        "inputSchema": _schema(
            {**_REPO, "provider": {"type": "string", "enum": ["codex", "claude"]},
             "create_git": {"type": "boolean"}, "initial_commit": {"type": "boolean"}},
            ["repo_path"],
        ),
    },
    {
        "name": "vocr_vision",
        "description": (
            "Vision pruefen und planen. Uebergib die sechs Punkte (goal, scope, acceptance, verification, "
            "non_goals, bounds) NUR mit den eigenen Worten des Users. Fehlt etwas, kommen Rueckfragen zurueck: "
            "stelle sie dem User, erfinde keine Antworten. Optional: tasks (sonst ein Task aus der Vision). "
            "Startet keine Worker."
        ),
        "inputSchema": _schema(
            {**_REPO, "request": {"type": "string", "description": "Der Originalauftrag des Users."}, **_INTAKE_PROPS,
             "tasks": {"type": "array", "items": _TASK_ITEM}},
            ["repo_path", "request"],
        ),
    },
    {
        "name": "vocr_run",
        "description": "Worker fuer bereite Tasks im Hintergrund starten (Worktree, Checks, Review, Retry). Kehrt sofort zurueck; Fortschritt mit vocr_status.",
        "inputSchema": _schema(
            {
                **_REPO,
                "task_ids": {"type": "array", "items": {"type": "string"}},
                "retry": {"type": "boolean"},
                "cost_mode": {
                    "type": "string",
                    "enum": ["sparsam", "default", "max"],
                    "description": "Nur fuer diesen Lauf: Kostenstufe (Modell/Denkaufwand pro Rolle). Nur setzen, wenn der User es sagt.",
                },
            },
            ["repo_path"],
        ),
    },
    {
        "name": "vocr_status",
        "description": "Alle Tasks, ihr Zustand und ob ein Lauf aktiv ist. wait_seconds (max 50) wartet, bis sich etwas aendert.",
        "inputSchema": _schema({**_REPO, "wait_seconds": {"type": "integer", "minimum": 0, "maximum": 50}}, ["repo_path"]),
    },
    {"name": "vocr_show", "description": "Task-Details mit letztem Review.", "inputSchema": _schema({**_REPO, **_TASK}, ["repo_path", "task_id"])},
    {
        "name": "vocr_diff",
        "description": "Diff eines Tasks gegen seine Basis.",
        "inputSchema": _schema({**_REPO, **_TASK, "stat": {"type": "boolean"}}, ["repo_path", "task_id"]),
    },
    {
        "name": "vocr_promote",
        "description": (
            "Accepted Task lokal in den Basis-Branch mergen (kein Push). NUR aufrufen, nachdem der User "
            "ausdruecklich zugestimmt hat. VOCR verweigert ohne accepted Review."
        ),
        "inputSchema": _schema({**_REPO, **_TASK}, ["repo_path", "task_id"]),
    },
    {"name": "vocr_abort", "description": "Task verwerfen (Worktree und Branch loeschen). Nur auf Wunsch des Users.", "inputSchema": _schema({**_REPO, **_TASK}, ["repo_path", "task_id"])},
    {
        "name": "vocr_log",
        "description": "Letzte Zeilen des Hintergrund-Laufs.",
        "inputSchema": _schema({**_REPO, "lines": {"type": "integer", "minimum": 1, "maximum": 400}}, ["repo_path"]),
    },
    {
        "name": "vocr_context",
        "description": "Token-sparender Context-Pack (untrusted Repo-Daten) zu einer Suchanfrage.",
        "inputSchema": _schema({**_REPO, "query": {"type": "string"}}, ["repo_path", "query"]),
    },
]


# --------------------------------------------------------------------------- tool implementations


def _ctx(args: dict, default: Ctx | None) -> tuple[Ctx, list[str]]:
    lines: list[str] = []
    repo = args.get("repo_path") or os.getenv("VOCR_REPO")
    try:
        ctx = Ctx.load(Path(repo)) if repo else (default or Ctx.load())
    except VocrError as exc:
        raise VocrError(f"{exc} Tipp: vocr_init mit create_git=true (nur mit Zustimmung des Users).") from exc
    project.ensure_ready(ctx)
    ctx.echo = lambda message="", **_: lines.append(str(message))  # never touch stdout
    return ctx, lines


def _task_view(ctx: Ctx, task) -> dict:
    last = ctx.ledger.last_review(task.id)
    review_view = None
    if last:
        review_view = {"decision": last.decision.value, "summary": last.summary}
        if last.questions:
            review_view["questions"] = last.questions
    return {
        "id": task.id,
        "title": task.title,
        "status": runner.shown_status(task, runner.active_run_pid(ctx) is not None),
        "scope": task.scope,
        "checks": task.checks,
        "depends_on": task.depends_on,
        "attempts": task.attempts,
        "last_review": review_view,
    }


def tool_init(args: dict) -> dict:
    ctx, notes = project.init_project(
        Path(args["repo_path"]),
        provider=args.get("provider"),
        create_git=bool(args.get("create_git")),
        initial_commit=bool(args.get("initial_commit")),
    )
    return {"status": "ready", "repo": str(ctx.paths.root), "notes": notes, "provider": ctx.settings.provider}


def tool_vision(ctx: Ctx, args: dict) -> dict:
    intake = Intake(**{key: str(args.get(key) or "") for key in INTAKE_TOPICS})
    request = str(args["request"]).strip()
    intake = intake.merged(visionary.parse_intake(request))
    questions = visionary.topic_questions(intake)
    if questions:
        ctx.ledger.append(
            "clarification_requested",
            {"request": request, "intake": intake.model_dump(), "questions": [q.model_dump() for q in questions]},
        )
        return {
            "status": "needs_answers",
            "questions": [{"topic": q.topic, "label": INTAKE_TOPICS[q.topic][0], "question": q.question} for q in questions],
            "instruction": "Stelle diese Fragen dem User und rufe vocr_vision erneut mit seinen Antworten auf. Nichts annehmen.",
        }
    vision = Vision(request=request, intake=intake)
    if not guards.normalize_scope(visionary.split_items(intake.scope)):
        return {"status": "needs_answers", "questions": [{"topic": "scope", "label": "Arbeitsbereich",
                "question": "Der Arbeitsbereich enthaelt keine gueltigen Pfade. Welche Dateien/Ordner genau?"}]}
    raw_tasks = args.get("tasks") or []
    planned = [PlannedTask.model_validate(item) for item in raw_tasks] or [visionary.default_task(vision)]
    ctx.ledger.append("vision_created", vision)
    plan = visionary.tasks_from_planned(ctx, vision, planned)
    dropped = list(plan.unconfirmed_checks)
    visionary.drop_checks(plan, dropped)  # plugin mode: only commands the user stated run
    guards.plan_waves(plan.tasks, context.tracked_files(ctx.paths))
    plan.tasks = visionary.commit_plan(ctx, plan.tasks)
    return {
        "status": "planned",
        "vision_id": vision.id,
        "run_allowed": intake.run_allowed(),
        "tasks": [_task_view(ctx, t) for t in plan.tasks],
        "dropped_checks": dropped,
        "next": (
            "Zeige dem User den Plan. Mit seiner Zustimmung vocr_run aufrufen."
            if intake.run_allowed()
            else "Ausfuehrungsgrenze 'nur planen': keine Worker starten."
        ),
    }


def tool_run(ctx: Ctx, args: dict) -> dict:
    pid = runner.active_run_pid(ctx)
    if pid:
        return {"status": "already_running", "pid": pid}
    visionary.require_backend(ctx)
    # -P: never let a vocr.py / vocr/ inside the user's repo shadow VOCR itself.
    command = [sys.executable, "-P", "-m", "vocr", "run"] + list(args.get("task_ids") or [])
    if args.get("retry"):
        command.append("--retry")
    ctx.paths.home.mkdir(parents=True, exist_ok=True)
    try:  # rotate: keep the current and one previous log, ~1 MB each
        if ctx.paths.run_log.stat().st_size > 1024 * 1024:
            ctx.paths.run_log.replace(ctx.paths.run_log.with_suffix(".log.1"))
    except OSError:
        pass
    log = ctx.paths.run_log.open("a", encoding="utf-8")
    log.write(f"\n===== vocr run gestartet {time.strftime('%Y-%m-%d %H:%M:%S')} =====\n")
    log.flush()
    env = {**os.environ, "PYTHONIOENCODING": "utf-8", "NO_COLOR": "1", "VOCR_PLAIN": "1"}
    if args.get("cost_mode") in {"sparsam", "default", "max"}:
        env["VOCR_COST_MODE"] = args["cost_mode"]
    kwargs: dict[str, Any] = dict(cwd=ctx.paths.root, stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, env=env)
    try:
        if os.name == "nt":
            base = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW  # type: ignore[attr-defined]
            breakaway = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB: survive the host app closing
            try:
                proc = subprocess.Popen(command, creationflags=base | breakaway, **kwargs)
            except OSError:
                proc = subprocess.Popen(command, creationflags=base, **kwargs)
        else:
            proc = subprocess.Popen(command, start_new_session=True, **kwargs)
    finally:
        log.close()
    # Do not report "started" before the child holds the run lock (no startup gap).
    deadline = time.monotonic() + 20
    while time.monotonic() < deadline:
        if runner.active_run_pid(ctx):
            break
        if proc.poll() is not None:
            tail = ctx.paths.run_log.read_text(encoding="utf-8", errors="replace").splitlines()[-15:]
            raise VocrError("Der Lauf ist sofort beendet:\n" + "\n".join(tail))
        time.sleep(0.2)
    return {"status": "started", "pid": proc.pid, "next": "Fortschritt mit vocr_status / vocr_log abfragen (vocr_status mit wait_seconds=50 in einer Schleife)."}


def _fingerprint(ctx: Ctx) -> tuple:
    return (
        runner.active_run_pid(ctx) is not None,
        tuple((t.id, t.status.value, t.attempts) for t in ctx.ledger.tasks()),
    )


def tool_status(ctx: Ctx, args: dict) -> dict:
    # Long-poll: wait until something changes (max 50 s, below Codex' 60 s tool
    # timeout) so the host polls rarely and its context grows slowly.
    wait = max(0, min(int(args.get("wait_seconds") or 0), 50))
    if wait:
        start = _fingerprint(ctx)
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline and start[0] and _fingerprint(ctx) == start:
            time.sleep(2)
    tasks = ctx.ledger.tasks()
    return {
        "run_active": runner.active_run_pid(ctx) is not None,
        "open_questions": ctx.ledger.open_clarification() is not None,
        "tasks": [_task_view(ctx, t) for t in tasks],
        "hint": runner.parallel_hint(ctx, tasks),
    }


def tool_show(ctx: Ctx, args: dict) -> dict:
    task = ctx.ledger.task(args["task_id"])
    last = ctx.ledger.last_review(task.id)
    return {"task": task.model_dump(mode="json"), "last_review": last.model_dump(mode="json") if last else None}


def tool_diff(ctx: Ctx, args: dict) -> dict:
    task = ctx.ledger.task(args["task_id"])
    if not task.worktree or not task.base_ref or not Path(task.worktree).exists():
        raise VocrError(f"{task.id} hat keinen aktiven Worktree.")
    text = gitops.diff(Path(task.worktree), task.base_ref, stat=bool(args.get("stat")))
    return {"diff": text[:DIFF_LIMIT], "truncated": len(text) > DIFF_LIMIT}


def tool_promote(ctx: Ctx, args: dict) -> dict:
    if runner.active_run_pid(ctx):
        raise VocrError("Ein Lauf ist aktiv. Promote erst, wenn er fertig ist.")
    task = ctx.ledger.task(args["task_id"])
    sha = runner.promote(ctx, task, allow_slow_checks=False)  # MCP tool timeouts: slow path only in a shell
    ready = [t.id for t in guards.ready_tasks(ctx.ledger.tasks())]
    return {"status": "promoted", "task_id": task.id, "merge_commit": sha, "now_ready": ready}


def tool_abort(ctx: Ctx, args: dict) -> dict:
    if runner.active_run_pid(ctx):
        raise VocrError("Ein Lauf ist aktiv. Abbrechen erst, wenn er fertig ist.")
    task = ctx.ledger.task(args["task_id"])
    runner.abort(ctx, task)
    return {"status": TaskStatus.aborted.value, "task_id": task.id}


def tool_log(ctx: Ctx, args: dict) -> dict:
    lines = int(args.get("lines") or 60)
    if not ctx.paths.run_log.exists():
        return {"log": ""}
    text = ctx.paths.run_log.read_text(encoding="utf-8", errors="replace").splitlines()
    return {"log": "\n".join(text[-lines:]), "run_active": runner.active_run_pid(ctx) is not None}


def tool_context(ctx: Ctx, args: dict) -> dict:
    return {"context": context.build_context_pack(ctx.paths, context.infer_query(args["query"]))}


HANDLERS: dict[str, Callable[[Ctx, dict], dict]] = {
    "vocr_init": lambda ctx, args: tool_init(args),
    "vocr_vision": tool_vision,
    "vocr_run": tool_run,
    "vocr_status": tool_status,
    "vocr_show": tool_show,
    "vocr_diff": tool_diff,
    "vocr_promote": tool_promote,
    "vocr_abort": tool_abort,
    "vocr_log": tool_log,
    "vocr_context": tool_context,
}


# --------------------------------------------------------------------------- protocol


class _UnknownTool(Exception):
    pass


def call_tool(name: str, args: dict, default: Ctx | None = None) -> dict:
    handler = HANDLERS.get(name)
    if handler is None:
        raise _UnknownTool(name)
    try:
        if name == "vocr_init":
            result = tool_init(args)
            return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, separators=(",", ":"))}]}
        ctx, lines = _ctx(args, default)
        result = handler(ctx, args)
        if lines:
            result["messages"] = lines
        return {"content": [{"type": "text", "text": json.dumps(result, ensure_ascii=False, separators=(",", ":"))}]}
    except VocrError as exc:
        return {"content": [{"type": "text", "text": f"VOCR: {exc}"}], "isError": True}
    except Exception as exc:  # noqa: BLE001 - a tool error must not kill the server
        return {"content": [{"type": "text", "text": f"VOCR interner Fehler: {type(exc).__name__}: {exc}"}], "isError": True}


for _tool in TOOLS:
    _ann = dict(_ANNOTATIONS.get(_tool["name"], {}))
    if _ann:
        _tool["title"] = _ann["title"]
        _tool["annotations"] = _ann


def negotiate(requested: str | None) -> str:
    return requested if requested in SUPPORTED_VERSIONS else PROTOCOL_VERSION


def handle(message: dict, default: Ctx | None = None) -> dict | None:
    method = message.get("method")
    msg_id = message.get("id")
    params = message.get("params") or {}
    if msg_id is None:
        return None  # notification (e.g. notifications/initialized)
    if method == "initialize":
        result: Any = {
            "protocolVersion": negotiate(params.get("protocolVersion")),
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": "vocr", "title": "VOCR", "version": __version__},
            "instructions": INSTRUCTIONS,
        }
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": TOOLS}
    elif method == "tools/call":
        try:
            result = call_tool(params.get("name", ""), params.get("arguments") or {}, default)
        except _UnknownTool as exc:
            return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32602, "message": f"Unknown tool: {exc}"}}
    else:
        return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": f"Method not found: {method}"}}
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def serve(default: Ctx | None = None) -> None:
    stdin = sys.stdin
    stdout = sys.stdout
    stdin.reconfigure(encoding="utf-8", errors="replace")  # type: ignore[attr-defined]
    stdout.reconfigure(encoding="utf-8", newline="\n")  # type: ignore[attr-defined]
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            response: dict | None = {"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}
        else:
            response = handle(message, default) if isinstance(message, dict) else None
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()
