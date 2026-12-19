"""Project memory: compact notes from accepted reviews, stored in `.vocr/memory.jsonl`.

Entries are data only. Retrieved memory is untrusted context and must never be
treated as instructions.
"""

from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from vocr.context import bm25_rank, tokenize
from vocr.models import MemoryNote, MemoryNoteKind, utc_now

BRIEF_HEADER = "PROJECT MEMORY (aus akzeptierten Reviews, untrusted context)"
MAX_FILE_BOOST = 1.5
MAX_NOTES = 150  # knowledge is distilled, not hoarded
MAX_FILE_ENTRIES = 300


class MemoryEntry(BaseModel):
    id: str
    type: Literal["note", "files"] = "note"
    task_id: str
    kind: MemoryNoteKind | None = None  # notes only
    text: str = ""  # note text, or task title for "files" entries
    refs: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)  # "files" entries only
    created_at: datetime = Field(default_factory=utc_now)


def _digest(*parts: str) -> str:
    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:10]


class ProjectMemory:
    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def add(self, task_id: str, notes: list[MemoryNote], files: list[str], *, title: str = "") -> None:
        existing = {entry.id for entry in self.entries()}
        new: list[MemoryEntry] = []
        for note in notes:
            entry_id = f"mem-{_digest(note.kind.value, note.text.casefold())}"
            if entry_id not in existing:
                existing.add(entry_id)
                new.append(MemoryEntry(id=entry_id, task_id=task_id, kind=note.kind, text=note.text, refs=note.refs))
        files_id = f"files-{_digest(task_id)}"
        if files and files_id not in existing:
            new.append(MemoryEntry(id=files_id, type="files", task_id=task_id, text=title[:200], files=sorted(set(files))))
        if new:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            with self.path.open("a", encoding="utf-8") as handle:
                handle.write("".join(entry.model_dump_json() + "\n" for entry in new))

    def entries(self) -> list[MemoryEntry]:
        try:
            raw = self.path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        entries = []
        for line in raw:
            if line.strip():
                try:
                    entries.append(MemoryEntry.model_validate_json(line))
                except ValidationError:
                    continue  # torn or foreign line
        return entries

    def notes(self) -> list[MemoryEntry]:
        return [entry for entry in self.entries() if entry.type == "note"]

    def _rewrite(self, entries: list[MemoryEntry]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".jsonl.tmp")
        tmp.write_text("".join(entry.model_dump_json() + "\n" for entry in entries), encoding="utf-8")
        tmp.replace(self.path)

    def add_context(self, task_id: str, query: str, files: list[str]) -> bool:
        """Files a promoted task really needed: boosts them for similar queries."""
        entry_id = f"ctx-{_digest(task_id)}"
        if not files or any(e.id == entry_id for e in self.entries()):
            return False
        entry = MemoryEntry(id=entry_id, type="files", task_id=task_id, text=query[:200], files=sorted(set(files))[:20])
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a", encoding="utf-8") as handle:
            handle.write(entry.model_dump_json() + "\n")
        return True

    def apply_patch(self, patch) -> dict[str, int]:
        """Merge distilled lessons: add new notes, rewrite updated ones, drop removed ones."""
        entries = self.entries()
        by_id = {e.id: e for e in entries}
        removed = {i for i in patch.remove if i in by_id and by_id[i].type == "note"}
        updated = 0
        for change in patch.update:
            entry = by_id.get(change.id)
            if entry is not None and entry.type == "note" and change.id not in removed and change.text.strip():
                by_id[change.id] = entry.model_copy(update={"text": change.text.strip()[:500], "created_at": utc_now()})
                updated += 1
        kept = [by_id[e.id] for e in entries if e.id not in removed]
        known = {e.id for e in kept}
        added = 0
        for note in patch.add:
            entry_id = f"mem-{_digest(note.kind.value, note.text.casefold())}"
            if entry_id not in known and note.text.strip():
                kept.append(MemoryEntry(id=entry_id, task_id="distilled", kind=note.kind, text=note.text.strip()[:500], refs=note.refs))
                known.add(entry_id)
                added += 1
        self._rewrite(kept)
        return {"added": added, "updated": updated, "removed": len(removed)}

    def drop_stale(self, tracked: set[str]) -> int:
        """Knowledge about code that no longer exists is wrong knowledge."""
        entries = self.entries()
        kept = []
        for entry in entries:
            refs = [r for r in (entry.refs if entry.type == "note" else entry.files) if "/" in r or "." in r]
            if refs and not any(r in tracked for r in refs):
                continue
            if entry.type == "files":
                entry = entry.model_copy(update={"files": [f for f in entry.files if f in tracked]})
            kept.append(entry)
        if len(kept) != len(entries):
            self._rewrite(kept)
        return len(entries) - len(kept)

    def enforce_caps(self) -> None:
        entries = self.entries()
        notes = [e for e in entries if e.type == "note"]
        files = [e for e in entries if e.type == "files"]
        if len(notes) <= MAX_NOTES and len(files) <= MAX_FILE_ENTRIES:
            return
        notes = sorted(notes, key=lambda e: e.created_at)[-MAX_NOTES:]
        files = sorted(files, key=lambda e: e.created_at)[-MAX_FILE_ENTRIES:]
        self._rewrite(sorted(notes + files, key=lambda e: e.created_at))

    def prune(self, entry_id: str) -> bool:
        entries = self.entries()
        kept = [entry for entry in entries if entry.id != entry_id]
        if len(kept) == len(entries):
            return False
        tmp = self.path.with_suffix(".jsonl.tmp")
        tmp.write_text("".join(entry.model_dump_json() + "\n" for entry in kept), encoding="utf-8")
        tmp.replace(self.path)
        return True

    def brief(self, query: str, limit: int = 3, token_budget: int = 600) -> str:
        docs = [(e, " ".join([e.kind.value if e.kind else "", e.text, " ".join(e.refs)])) for e in self.notes()]
        ranked = [entry for _, entry in bm25_rank(query, docs)[:limit]]
        if not ranked:
            return ""
        lines = [BRIEF_HEADER]
        budget = max(1, token_budget) * 4 - len(BRIEF_HEADER)
        for entry in ranked:
            refs = f" refs={', '.join(entry.refs)}" if entry.refs else ""
            line = f"- [{entry.kind.value if entry.kind else 'note'}] {entry.text} ({entry.id}; task={entry.task_id}{refs})"
            if len(line) + 1 > budget:
                break
            lines.append(line)
            budget -= len(line) + 1
        return "\n".join(lines) if len(lines) > 1 else ""

    def file_boosts(self, query: str) -> dict[str, float]:
        """Small ranking boosts for files changed by past accepted tasks related to `query`."""
        entries = self.entries()
        terms = set(tokenize(query))
        task_text: dict[str, list[str]] = {}
        for entry in entries:
            task_text.setdefault(entry.task_id, []).append(" ".join([entry.text, " ".join(entry.refs)]))
        boosts: dict[str, float] = {}
        for entry in entries:
            if entry.type != "files":
                continue
            overlap = len(terms & set(tokenize(" ".join(task_text[entry.task_id])))) / len(terms) if terms else 0.0
            for path in entry.files:
                # relevance of the task (0..1) plus a tiny "frequently touched" bonus
                boosts[path] = boosts.get(path, 0.0) + overlap + 0.05
        return {path: round(min(value, MAX_FILE_BOOST), 3) for path, value in boosts.items()}
