import json
from pathlib import Path

from vocr import sessions
from vocr.config import Paths, Settings
from vocr.ledger import Ledger
from vocr.memory import ProjectMemory
from vocr.models import BackendResult, MemoryNote, MemoryNoteKind, Task, TaskStatus, Usage
from vocr.prompts import MemoryPatch, NoteUpdate


def _repo(tmp_path: Path) -> Paths:
    (tmp_path / ".git").mkdir()
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "a.py").write_text("x = 1\n", encoding="utf-8")
    (tmp_path / "src" / "b.py").write_text("y = 2\n", encoding="utf-8")
    return Paths(tmp_path)


def test_extract_files_from_claude_and_codex_events(tmp_path):
    paths = _repo(tmp_path)
    claude = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": str(tmp_path / "src" / "a.py")}},
        {"type": "tool_use", "name": "Edit", "input": {"file_path": str(tmp_path / "src" / "b.py")}},
        {"type": "tool_use", "name": "Read", "input": {"file_path": str(tmp_path / ".vocr" / "VOCR_TASK.json")}},
    ]}})
    codex = "\n".join([
        json.dumps({"type": "item.completed", "item": {"type": "command_execution", "command": "sed -n 1,20p src/a.py"}}),
        json.dumps({"type": "item.completed", "item": {"type": "file_change", "changes": [{"path": "src/b.py", "kind": "update"}]}}),
    ])
    assert sessions.extract_files(claude, [paths.root]) == (["src/a.py"], ["src/b.py"])
    assert sessions.extract_files(codex, [paths.root]) == (["src/a.py"], ["src/b.py"])


def test_record_flags_reads_outside_slice(tmp_path):
    paths = _repo(tmp_path)
    log = json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Read", "input": {"file_path": "src/a.py"}},
        {"type": "tool_use", "name": "Read", "input": {"file_path": "src/b.py"}},
    ]}})
    result = BackendResult(backend="claude", exit_code=0, text="done", log=log, usage=Usage(input_tokens=10))
    entry = sessions.record(paths, task_id="T1", role="worker", result=result, roots=[paths.root], slice_text="- src/a.py (seed): x\n")
    assert entry.outside_slice == ["src/b.py"]
    assert sessions.slice_stats(paths)["hit_rate"] == 0.5


class _Ctx:
    def __init__(self, paths: Paths, settings: Settings):
        self.paths, self.settings, self.ledger = paths, settings, Ledger(paths.ledger)
        self.echo = lambda *a, **k: None

    def record(self, role, task_id=None, **_):
        return lambda result: None


def test_compact_learns_from_promoted_and_deletes(tmp_path, monkeypatch):
    paths = _repo(tmp_path)
    ctx = _Ctx(paths, Settings(session_cap_mb=0.000001))
    ctx.ledger.add_task(Task(id="T1", vision_id="V", title="feature a", scope=["src/**"], context_query="feature a"))
    ctx.ledger.add_task(Task(id="T2", vision_id="V", title="other", scope=["src/**"]))
    ctx.ledger.update_task("T1", status=TaskStatus.promoted)
    ctx.ledger.update_task("T2", status=TaskStatus.needs_changes)
    log = json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Read", "input": {"file_path": "src/b.py"}}]}})
    for tid in ("T1", "T2"):
        sessions.record(paths, task_id=tid, role="worker", result=BackendResult(backend="claude", exit_code=0, text='{"summary":"ok"}', log=log), roots=[paths.root], slice_text="- src/a.py (seed): x")

    from vocr import backends

    class Fake:
        name = "claude"

        def available(self):
            return True

    monkeypatch.setattr(backends, "planner_backend", lambda settings: Fake())
    monkeypatch.setattr(backends, "run_structured", lambda *a, **k: MemoryPatch(add=[MemoryNote(kind=MemoryNoteKind.convention, text="Use src/b.py helpers", refs=["src/b.py"])]))
    monkeypatch.setattr(sessions, "_tracked", lambda p: ["src/a.py", "src/b.py"])
    summary = sessions.compact(ctx)
    assert summary["context_hints"] == 1 and summary["added"] == 1 and summary["sessions_deleted"] == 1
    remaining = [e.task_id for _, e in sessions.load(paths)]
    assert remaining == ["T2"]  # open task keeps its protocol
    memory = ProjectMemory(paths.memory)
    assert memory.file_boosts("feature a").get("src/b.py", 0) > 0


def test_memory_patch_merge_and_stale_drop(tmp_path):
    memory = ProjectMemory(tmp_path / "memory.jsonl")
    memory.add("T1", [MemoryNote(kind=MemoryNoteKind.convention, text="old rule", refs=["src/gone.py"]),
                      MemoryNote(kind=MemoryNoteKind.decision, text="keep me", refs=[])], [])
    ids = {n.text: n.id for n in memory.notes()}
    changes = memory.apply_patch(MemoryPatch(update=[NoteUpdate(id=ids["keep me"], text="keep me, refined")]))
    assert changes["updated"] == 1
    assert memory.drop_stale({"src/a.py"}) == 1
    assert [n.text for n in memory.notes()] == ["keep me, refined"]


def test_ledger_compaction_folds_closed_tasks(tmp_path):
    ledger = Ledger(tmp_path / "ledger.jsonl")
    ledger.add_task(Task(id="T1", vision_id="V", title="done", scope=["a"]))
    ledger.add_task(Task(id="T2", vision_id="V", title="open", scope=["b"]))
    for _ in range(30):
        ledger.update_task("T1", attempts=1)
    ledger.update_task("T1", status=TaskStatus.promoted)
    before = len(ledger.events())
    assert not ledger.compact_if_large(max_bytes=1)  # closed too recently
    assert ledger.compact_if_large(max_bytes=1, keep_days=0)
    tasks = {t.id: t for t in Ledger(tmp_path / "ledger.jsonl").tasks()}
    assert tasks["T1"].status == TaskStatus.promoted and tasks["T2"].status == TaskStatus.planned
    assert len(Ledger(tmp_path / "ledger.jsonl").events()) < before
