"""Append-only workflow ledger at `.vocr/ledger.jsonl`.

All durable state is an event; current task state is a replay of
`task_created` + `task_updated` events. Writes are serialized with a thread
lock plus a lock file so parallel workers and concurrent `vocr` processes
cannot interleave lines.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator

from pydantic import BaseModel

from vocr.config import VocrError
from vocr.models import LedgerEvent, Review, Task, TaskStatus, Usage, Vision, utc_now

_SECRET_RE = re.compile(
    r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
    r"|\b(?:sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16}|xox[baprs]-[A-Za-z0-9-]{10,})\b"
)
_THREAD_LOCK = threading.RLock()
_STALE_LOCK_SECONDS = 30.0


def redact(value: object) -> object:
    if isinstance(value, str):
        return _SECRET_RE.sub("[REDACTED]", value)
    if isinstance(value, dict):
        return {key: redact(item) for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item) for item in value]
    return value


class Ledger:
    def __init__(self, path: Path) -> None:
        self.path = path
        self.lock_path = path.with_suffix(".lock")
        self._cache_stat: tuple[int, int, int, int] | None = None
        self._cache_id: tuple[int, int] | None = None
        self._cache_offset: int = 0
        self._cache_tail: bytes = b""
        self._cache_events: list[LedgerEvent] = []

    def _reset_cache(self) -> None:
        self._cache_stat = None
        self._cache_id = None
        self._cache_offset = 0
        self._cache_tail = b""
        self._cache_events = []

    # ------------------------------------------------------------------ io

    @contextmanager
    def _locked(self) -> Iterator[None]:
        with _THREAD_LOCK:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            deadline = time.monotonic() + 10.0
            while True:
                try:
                    fd = os.open(self.lock_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
                    os.close(fd)
                    break
                except FileExistsError:
                    try:
                        age = time.time() - self.lock_path.stat().st_mtime
                    except FileNotFoundError:
                        continue
                    if age > _STALE_LOCK_SECONDS:
                        self.lock_path.unlink(missing_ok=True)
                        continue
                    if time.monotonic() > deadline:
                        raise VocrError(f"Ledger ist gesperrt ({self.lock_path}). Laeuft noch ein anderes vocr?")
                    time.sleep(0.05)
            try:
                yield
            finally:
                self.lock_path.unlink(missing_ok=True)

    def compact_if_large(self, max_bytes: int = 5 * 1024 * 1024, keep_days: int = 14) -> bool:
        """Fold finished tasks into one snapshot event each, drop history that
        no longer informs anything. Open tasks keep their full history; usage
        stats stay (bounded) for budgets and measured speedups."""
        try:
            if self.path.stat().st_size < max_bytes:
                return False
        except FileNotFoundError:
            return False
        events = self.events()
        tasks = {t.id: t for t in self.tasks()}
        now = utc_now()
        closed = {
            tid
            for tid, t in tasks.items()
            if t.status.value in {"promoted", "aborted"} and (now - t.updated_at).days >= keep_days
        }
        if not closed:
            return False
        live_bases = {t.base_ref for t in tasks.values() if t.id not in closed and t.base_ref}
        kept: list[LedgerEvent] = []
        last_review: dict[str, LedgerEvent] = {}
        usage: list[LedgerEvent] = []
        waves: list[LedgerEvent] = []
        snapshots_done: set[str] = set()
        for event in events:
            tid = event.payload.get("task_id") or (event.payload.get("id") if event.type == "task_created" else None)
            if event.type == "usage_recorded":
                usage.append(event)
            elif event.type == "wave_executed":
                waves.append(event)
            elif event.type == "baseline_recorded":
                if event.payload.get("base_ref") in live_bases:
                    kept.append(event)
            elif tid in closed:
                if event.type == "review_recorded":
                    last_review[tid] = event
                elif event.type == "task_created" and tid not in snapshots_done:
                    snapshots_done.add(tid)
                    kept.append(event.model_copy(update={"payload": tasks[tid].model_dump(mode="json")}))
                # task_updated / worker_reported etc. of closed tasks fold into the snapshot
            else:
                kept.append(event)
        kept += list(last_review.values()) + usage[-2000:] + waves[-200:]
        kept.sort(key=lambda e: e.created_at)
        with self._locked():
            backup = self.path.with_suffix(".jsonl.bak")
            tmp = self.path.with_suffix(".jsonl.tmp")
            tmp.write_text("".join(e.model_dump_json() + "\n" for e in kept), encoding="utf-8")
            self.path.replace(backup)  # one rolling backup, overwritten next time
            tmp.replace(self.path)
            self._reset_cache()
        return True

    def append(self, event_type: str, payload: BaseModel | dict) -> LedgerEvent:
        data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
        event = LedgerEvent(type=event_type, payload=redact(data))  # type: ignore[arg-type]
        line = event.model_dump_json() + "\n"
        with self._locked():
            with self.path.open("a+b") as probe:  # a torn last line must not swallow this event
                if probe.seek(0, os.SEEK_END) > 0:
                    probe.seek(-1, os.SEEK_END)
                    if probe.read(1) != b"\n":
                        line = "\n" + line
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
                handle.flush()
            self._cache_stat = None  # force cheap incremental stat check on next read
        return event

    def events(self) -> list[LedgerEvent]:
        with _THREAD_LOCK:
            try:
                st = self.path.stat()
            except FileNotFoundError:
                self._reset_cache()
                return []
            stat_key = (st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns)
            if self._cache_stat == stat_key:
                return list(self._cache_events)

            file_id = (st.st_dev, st.st_ino)
            incremental = (
                self._cache_id == file_id
                and self._cache_offset > 0
                and st.st_size >= self._cache_offset
            )
            with self.path.open("rb") as handle:
                if incremental and self._cache_tail:
                    back = len(self._cache_tail)
                    handle.seek(self._cache_offset - back)
                    if handle.read(back) != self._cache_tail:
                        incremental = False
                if incremental:
                    handle.seek(self._cache_offset)
                    events = list(self._cache_events)
                    offset = self._cache_offset
                else:
                    handle.seek(0)
                    events = []
                    offset = 0

                trailing: list[LedgerEvent] = []
                tail_bytes = self._cache_tail if incremental else b""
                while True:
                    raw = handle.readline()
                    if not raw:
                        break
                    complete = raw.endswith(b"\n")
                    text = raw.decode("utf-8", errors="replace").strip()
                    if complete:
                        offset += len(raw)
                        tail_bytes = (tail_bytes + raw)[-16:]
                    if not text:
                        continue
                    try:
                        parsed = LedgerEvent.model_validate_json(text)
                    except ValueError:
                        # A torn last line (crash mid-write) must not brick the ledger.
                        continue
                    if complete:
                        events.append(parsed)
                    else:
                        trailing.append(parsed)

            self._cache_stat = stat_key if (not trailing and offset == st.st_size) else None
            self._cache_id = file_id
            self._cache_offset = offset
            self._cache_tail = tail_bytes
            self._cache_events = events
            return list(events) + trailing

    # ------------------------------------------------------------------ views

    def visions(self) -> list[Vision]:
        return [Vision.model_validate(e.payload) for e in self.events() if e.type == "vision_created"]

    def vision(self, vision_id: str) -> Vision | None:
        return next((v for v in self.visions() if v.id == vision_id), None)

    def tasks(self) -> list[Task]:
        tasks: dict[str, Task] = {}
        for event in self.events():
            if event.type == "task_created":
                task = Task.model_validate(event.payload)
                tasks[task.id] = task
            elif event.type == "task_updated":
                task_id = event.payload.get("task_id")
                if task_id in tasks:
                    merged = tasks[task_id].model_dump()
                    merged.update(event.payload.get("changes", {}))
                    tasks[task_id] = Task.model_validate(merged)
        return list(tasks.values())

    def task(self, task_id: str) -> Task:
        """Exact id, or a unique case-insensitive prefix/suffix ('t3' -> 'T3')."""
        tasks = self.tasks()
        wanted = task_id.strip().lower()
        exact = [t for t in tasks if t.id.lower() == wanted]
        if exact:
            return exact[0]
        matches = [t for t in tasks if t.id.lower().startswith(wanted)]
        if len(matches) == 1:
            return matches[0]
        if not matches:
            raise VocrError(f"Task '{task_id}' nicht gefunden. `vocr status` zeigt alle Tasks.")
        raise VocrError(f"Task-ID '{task_id}' ist mehrdeutig: {', '.join(t.id for t in matches)}")

    def next_task_number(self) -> int:
        numbers = [int(t.id[1:]) for t in self.tasks() if t.id[:1] == "T" and t.id[1:].isdigit()]
        return max(numbers, default=0) + 1

    def add_task(self, task: Task) -> Task:
        self.append("task_created", task)
        return task

    def update_task(self, task_id: str, **changes: object) -> Task:
        task = self.task(task_id)
        if "status" in changes and isinstance(changes["status"], TaskStatus):
            changes["status"] = changes["status"].value
        changes["updated_at"] = utc_now().isoformat()
        self.append("task_updated", {"task_id": task.id, "changes": changes})
        return self.task(task.id)

    def reviews(self, task_id: str | None = None) -> list[Review]:
        reviews = [Review.model_validate(e.payload) for e in self.events() if e.type == "review_recorded"]
        return [r for r in reviews if task_id is None or r.task_id == task_id]

    def last_review(self, task_id: str) -> Review | None:
        reviews = self.reviews(task_id)
        return reviews[-1] if reviews else None

    def record_usage(self, *, task_id: str | None, role: str, backend: str, usage: Usage, seconds: float) -> None:
        self.append(
            "usage_recorded",
            {"task_id": task_id, "role": role, "backend": backend, "usage": usage.model_dump(), "seconds": seconds},
        )

    def usage_events(self) -> list[dict]:
        return [e.payload for e in self.events() if e.type == "usage_recorded"]

    def worker_reports(self, task_id: str | None = None) -> list[dict]:
        reports = [e.payload for e in self.events() if e.type == "worker_reported"]
        return [r for r in reports if task_id is None or r.get("task_id") == task_id]

    def median_worker_tokens(self) -> float | None:
        """Median total tokens per worker attempt across recorded worker runs (needs >= 2 samples)."""
        import statistics

        totals = []
        for event in self.usage_events():
            if event.get("role") != "worker":
                continue
            usage = event.get("usage") or {}
            total = int(usage.get("input_tokens") or 0) + int(usage.get("output_tokens") or 0)
            if total > 0:
                totals.append(total)
        if len(totals) < 2:
            return None
        return float(statistics.median(totals))

    def open_clarification(self) -> dict | None:
        """Latest clarification that has not been followed by a vision."""
        pending: dict | None = None
        for event in self.events():
            if event.type == "clarification_requested":
                pending = event.payload
            elif event.type in {"vision_created", "clarification_closed"}:
                pending = None
        return pending
