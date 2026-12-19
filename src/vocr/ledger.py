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

_SECRET_RE = re.compile(r"\b(sk-[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})\b")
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

    def append(self, event_type: str, payload: BaseModel | dict) -> LedgerEvent:
        data = payload.model_dump(mode="json") if isinstance(payload, BaseModel) else payload
        event = LedgerEvent(type=event_type, payload=redact(data))  # type: ignore[arg-type]
        line = event.model_dump_json() + "\n"
        with self._locked():
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write(line)
        return event

    def events(self) -> list[LedgerEvent]:
        if not self.path.exists():
            return []
        events: list[LedgerEvent] = []
        with self.path.open("r", encoding="utf-8") as handle:
            for number, line in enumerate(handle, start=1):
                if not line.strip():
                    continue
                try:
                    events.append(LedgerEvent.model_validate_json(line))
                except ValueError:
                    # A torn last line (crash mid-write) must not brick the ledger.
                    continue
        return events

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

    def open_clarification(self) -> dict | None:
        """Latest clarification that has not been followed by a vision."""
        pending: dict | None = None
        for event in self.events():
            if event.type == "clarification_requested":
                pending = event.payload
            elif event.type in {"vision_created", "clarification_closed"}:
                pending = None
        return pending
