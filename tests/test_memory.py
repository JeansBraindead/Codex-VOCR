from __future__ import annotations

from pathlib import Path

from vocr.memory import BRIEF_HEADER, ProjectMemory
from vocr.models import MemoryNote, MemoryNoteKind


def _note(kind: str, text: str, refs: list[str] | None = None) -> MemoryNote:
    return MemoryNote(kind=MemoryNoteKind(kind), text=text, refs=refs or [])


def test_add_dedupe_and_files(tmp_path: Path) -> None:
    memory = ProjectMemory(tmp_path / ".vocr" / "memory.jsonl")
    memory.add("T-1", [_note("convention", "Use pydantic for config"), _note("convention", "Use pydantic for config")],
               ["src/config.py"], title="Config loader")  # fmt: skip
    memory.add("T-2", [_note("convention", "Use pydantic for config"), _note("check", "Run pytest -q")], ["src/a.py"])
    memory.add("T-2", [], ["src/a.py"])  # same task files recorded once
    entries = memory.entries()
    assert [e.type for e in entries].count("files") == 2
    assert [e.text for e in memory.notes()] == ["Use pydantic for config", "Run pytest -q"]
    files_entry = next(e for e in entries if e.task_id == "T-1" and e.type == "files")
    assert files_entry.files == ["src/config.py"] and files_entry.text == "Config loader"


def test_brief_and_prune(tmp_path: Path) -> None:
    memory = ProjectMemory(tmp_path / "memory.jsonl")
    assert memory.brief("anything") == ""
    memory.add("T-1", [_note("decision", "Invoices are rounded to cents", ["src/billing.py"]),
                       _note("term", "Tenant means customer account")], [])  # fmt: skip
    brief = memory.brief("invoice rounding cents")
    assert brief.startswith(BRIEF_HEADER)
    assert "Invoices are rounded" in brief and "Tenant" not in brief
    assert memory.brief("unrelated zebra") == ""
    assert memory.brief("invoices cents", token_budget=1) == ""

    entry_id = memory.notes()[0].id
    assert memory.prune(entry_id) is True
    assert memory.prune(entry_id) is False
    assert memory.brief("invoices cents") == ""


def test_torn_lines_tolerated(tmp_path: Path) -> None:
    path = tmp_path / "memory.jsonl"
    memory = ProjectMemory(path)
    memory.add("T-1", [_note("decision", "Keep the CLI shell-only")], [])
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"id": "mem-broken", "task_id": \n')
        handle.write("not json at all\n")
    memory.add("T-2", [_note("check", "Run ruff")], [])
    assert [e.text for e in memory.notes()] == ["Keep the CLI shell-only", "Run ruff"]
    assert memory.prune(memory.notes()[1].id)
    assert [e.text for e in memory.notes()] == ["Keep the CLI shell-only"]


def test_file_boosts(tmp_path: Path) -> None:
    memory = ProjectMemory(tmp_path / "memory.jsonl")
    assert memory.file_boosts("billing") == {}
    memory.add("T-1", [_note("decision", "Billing invoices use decimal")], ["src/billing.py", "src/money.py"],
               title="Fix invoice billing")  # fmt: skip
    memory.add("T-2", [_note("convention", "Auth tokens expire")], ["src/auth.py"], title="Auth tokens")
    memory.add("T-3", [], ["src/billing.py"], title="Billing invoice rounding")
    boosts = memory.file_boosts("billing invoice")
    assert boosts["src/billing.py"] > boosts["src/money.py"] > boosts["src/auth.py"]
    assert boosts["src/billing.py"] <= 1.5
    assert boosts["src/auth.py"] < 0.1  # frequency-only bonus
