"""VOCR's own session store and its periodic distillation ("compaction").

Spawned model CLIs never write to the user's history (`codex exec --ephemeral`,
`claude --no-session-persistence`). Instead VOCR keeps a compact protocol of
every call in `.vocr/sessions/`: which files were read and edited, whether the
reads stayed inside the graph slice, the final message and token usage.

When the folder outgrows `session_cap_mb` (like a chat that gets compacted),
the sessions of finished tasks are evaluated and merged into project knowledge,
then deleted:

- deterministic: files a promoted task really needed become context hints for
  similar future tasks (slices learn what they missed);
- one cheap model call merges new lessons into the existing notes (add,
  update, remove), resolving contradictions in favour of newer evidence;
- notes whose referenced files vanished are dropped; memory stays capped.

Session content is untrusted (it contains repository text) and is fenced as
such whenever it reaches a model.
"""

from __future__ import annotations

import json
import re
import time
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, Field, ValidationError

from vocr.config import Paths, VocrError
from vocr.models import BackendResult, TaskStatus, Usage, utc_now

TEXT_CAP = 2000
_SLICE_LINE_RE = re.compile(r"^- (\S+) \(", re.MULTILINE)
_PATHISH_RE = re.compile(r"[\w./\\-]+\.[A-Za-z0-9]{1,6}")
STALE_DAYS = 30


class SessionRecord(BaseModel):
    task_id: str | None = None
    role: str
    backend: str
    at: datetime = Field(default_factory=utc_now)
    exit_code: int = 0
    reads: list[str] = Field(default_factory=list)
    edits: list[str] = Field(default_factory=list)
    slice_files: list[str] = Field(default_factory=list)
    outside_slice: list[str] = Field(default_factory=list)
    text: str = ""
    turns: int = 0  # model round trips (each resends the whole context)
    usage: Usage | None = None


def sessions_dir(paths: Paths) -> Path:
    return paths.home / "sessions"


def slice_files(slice_text: str) -> list[str]:
    return _SLICE_LINE_RE.findall(slice_text or "")


# --------------------------------------------------------------------------- extraction


def _relativize(raw: str, roots: list[Path]) -> str | None:
    raw = raw.strip().strip("'\"`")
    if not raw or raw.startswith("-"):
        return None
    candidate = Path(raw)
    for root in roots:
        try:
            if candidate.is_absolute():
                rel = candidate.resolve().relative_to(root.resolve())
            else:
                rel = Path(raw)
                if not (root / rel).is_file():
                    continue
            text = rel.as_posix()
            if text.startswith(".vocr/") or text.startswith(".git/") or ".." in rel.parts:
                return None
            return text
        except (ValueError, OSError):
            continue
    return None


def count_turns(log: str) -> int:
    """Claude: num_turns of the result event; Codex: completed tool items + 1."""
    tools = 0
    for line in reversed(log.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict) and event.get("type") == "result" and isinstance(event.get("num_turns"), int):
            return int(event["num_turns"])
        item = event.get("item") if isinstance(event, dict) else None
        if event.get("type") == "item.completed" and isinstance(item, dict) and item.get("type") in {"command_execution", "file_change", "mcp_tool_call"}:
            tools += 1
    return tools + 1 if tools else 0


def extract_files(log: str, roots: list[Path]) -> tuple[list[str], list[str]]:
    """Files read and edited, from Claude stream-json tool calls or Codex
    --json command/file_change events. Best effort; never raises."""
    reads: set[str] = set()
    edits: set[str] = set()
    for line in log.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        # Claude: {"type":"assistant","message":{"content":[{"type":"tool_use","name":"Read","input":{...}}]}}
        message = event.get("message") if event.get("type") == "assistant" else None
        for item in (message or {}).get("content") or []:
            if not isinstance(item, dict) or item.get("type") != "tool_use":
                continue
            data = item.get("input") or {}
            target = data.get("file_path") or data.get("notebook_path")
            rel = _relativize(str(target), roots) if target else None
            if not rel:
                continue
            (edits if item.get("name") in {"Edit", "Write", "MultiEdit", "NotebookEdit"} else reads).add(rel)
        # Codex: {"type":"item.completed","item":{"type":"command_execution","command":"..."}}
        item = event.get("item") if str(event.get("type", "")).startswith("item.") else None
        if isinstance(item, dict):
            if item.get("type") == "command_execution":
                for token in _PATHISH_RE.findall(str(item.get("command") or "")):
                    rel = _relativize(token, roots)
                    if rel:
                        reads.add(rel)
            elif item.get("type") == "file_change":
                for change in item.get("changes") or []:
                    rel = _relativize(str((change or {}).get("path") or ""), roots)
                    if rel:
                        edits.add(rel)
    return sorted(reads), sorted(edits)


def record(
    paths: Paths,
    *,
    task_id: str | None,
    role: str,
    result: BackendResult,
    roots: list[Path],
    slice_text: str = "",
) -> SessionRecord | None:
    """Store one call's compact protocol. Never fails the run."""
    try:
        reads, edits = extract_files(result.log, roots)
        in_slice = slice_files(slice_text)
        outside = [path for path in reads if in_slice and path not in in_slice and path not in edits]
        entry = SessionRecord(
            task_id=task_id,
            role=role,
            backend=result.backend,
            exit_code=result.exit_code,
            reads=reads,
            edits=edits,
            slice_files=in_slice,
            outside_slice=outside,
            text=(result.text or "")[:TEXT_CAP],
            turns=count_turns(result.log),
            usage=result.usage,
        )
        folder = sessions_dir(paths)
        folder.mkdir(parents=True, exist_ok=True)
        name = f"{int(time.time() * 1000)}-{task_id or 'repo'}-{role}.json"
        (folder / name).write_text(entry.model_dump_json(), encoding="utf-8")
        return entry
    except Exception:  # noqa: BLE001 - observability must never break a run
        return None


def load(paths: Paths) -> list[tuple[Path, SessionRecord]]:
    folder = sessions_dir(paths)
    if not folder.is_dir():
        return []
    out = []
    for path in sorted(folder.glob("*.json")):
        try:
            out.append((path, SessionRecord.model_validate_json(path.read_text(encoding="utf-8"))))
        except (OSError, ValidationError):
            path.unlink(missing_ok=True)  # torn record: worthless
    return out


def size_bytes(paths: Paths) -> int:
    folder = sessions_dir(paths)
    return sum(p.stat().st_size for p in folder.glob("*.json")) if folder.is_dir() else 0


def slice_stats(paths: Paths) -> dict:
    """How well slices fit: share of worker reads that stayed inside the slice."""
    reads = outside = 0
    for _, entry in load(paths):
        if entry.role == "worker" and entry.slice_files:
            reads += len([r for r in entry.reads if r not in entry.edits])
            outside += len(entry.outside_slice)
    return {"worker_reads": reads, "outside_slice": outside, "hit_rate": round(1 - outside / reads, 3) if reads else None}


# --------------------------------------------------------------------------- compaction


def compact(ctx, *, force: bool = False) -> dict | None:
    """Distill finished tasks' sessions into project knowledge, then delete them.

    Runs when the store exceeds `session_cap_mb` (or force). Sessions of open
    tasks stay until their task is promoted or aborted."""
    from vocr import backends
    from vocr.memory import ProjectMemory
    from vocr.prompts import MemoryPatch, distill_prompt

    paths = ctx.paths
    cap = int(ctx.settings.session_cap_mb * 1024 * 1024)
    if not force and size_bytes(paths) < cap:
        return None
    records = load(paths)
    if not records:
        return None
    tasks = {t.id: t for t in ctx.ledger.tasks()}
    now = utc_now()
    learn: dict[str, list[SessionRecord]] = {}
    done: list[Path] = []
    for path, entry in records:
        task = tasks.get(entry.task_id or "")
        if task is not None and task.status == TaskStatus.promoted:
            learn.setdefault(task.id, []).append(entry)
            done.append(path)
        elif task is None or task.status == TaskStatus.aborted or (now - entry.at).days > STALE_DAYS:
            done.append(path)  # nothing reliable to learn from

    memory = ProjectMemory(paths.memory)
    hints = 0
    evidence: list[str] = []
    for task_id, entries in learn.items():
        task = tasks[task_id]
        needed = sorted({f for e in entries if e.role == "worker" for f in (*e.reads, *e.edits)})
        if needed and memory.add_context(task_id, task.context_query or task.title, needed):
            hints += 1
        reviews = [r for r in ctx.ledger.reviews(task_id) if r.findings]
        lessons = [f"[{f.severity}] {f.path or ''} {f.body}".strip() for r in reviews for f in r.findings][:8]
        worker_texts = [e.text[:400] for e in entries if e.role == "worker" and e.text][:2]
        if lessons or worker_texts:
            evidence.append(
                json.dumps(
                    {"task": task_id, "title": task.title, "fixed_findings": lessons, "worker_reports": worker_texts},
                    ensure_ascii=False,
                    separators=(",", ":"),
                )
            )

    changes = {"added": 0, "updated": 0, "removed": 0}
    if evidence:
        settings = ctx.settings
        if settings.cost_mode == "default" and not settings.planner_model:
            settings = settings.model_copy(update={"cost_mode": "sparsam"})  # bookkeeping, not engineering
        backend = backends.planner_backend(settings)
        if backend.available():
            existing = [{"id": n.id, "kind": n.kind.value if n.kind else "note", "text": n.text} for n in memory.notes()]
            try:
                patch = backends.run_structured(
                    backend,
                    distill_prompt(existing, evidence),
                    MemoryPatch,
                    cwd=paths.root,
                    timeout=600,
                    on_result=ctx.record("distill", None),
                )
                changes = memory.apply_patch(patch)
            except VocrError as exc:
                ctx.echo(f"Wissens-Abgleich uebersprungen: {exc}", color="yellow")
                done = [p for p in done if not any(p.name.split("-", 2)[1] == t for t in learn)]  # retry later
    removed_stale = memory.drop_stale(set(_tracked(paths)))
    memory.enforce_caps()
    for path in done:
        path.unlink(missing_ok=True)
    summary = {"sessions_deleted": len(done), "context_hints": hints, "stale_notes": removed_stale, **changes}
    ctx.ledger.append("sessions_compacted", summary)
    return summary


def _tracked(paths: Paths) -> list[str]:
    from vocr.context import tracked_files

    return tracked_files(paths)
