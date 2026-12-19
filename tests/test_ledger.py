from __future__ import annotations

import json
import threading

import pytest

from vocr.config import VocrError
from vocr.ledger import Ledger, redact
from vocr.models import Intake, Task, TaskStatus, Vision


def make_ledger(tmp_path) -> Ledger:
    return Ledger(tmp_path / ".vocr" / "ledger.jsonl")


def make_task(task_id: str) -> Task:
    return Task(id=task_id, vision_id="V-1", title=f"title {task_id}", scope=["src/**"])


def test_append_and_replay(tmp_path):
    ledger = make_ledger(tmp_path)
    vision = Vision(request="mach was", intake=Intake(goal="g"))
    ledger.append("vision_created", vision)
    ledger.add_task(make_task("T1"))
    events = ledger.events()
    assert [e.type for e in events] == ["vision_created", "task_created"]
    assert ledger.vision(vision.id).request == "mach was"
    assert [t.id for t in ledger.tasks()] == ["T1"]
    assert not ledger.lock_path.exists()


def test_update_task_merges_changes(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.add_task(make_task("T1"))
    ledger.update_task("T1", status=TaskStatus.running, attempts=1)
    task = ledger.update_task("T1", branch="vocr/T1")
    assert task.status == TaskStatus.running
    assert task.attempts == 1
    assert task.branch == "vocr/T1"
    assert task.title == "title T1"
    assert ledger.next_task_number() == 2


def test_prefix_lookup(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.add_task(make_task("T1"))
    ledger.add_task(make_task("T2"))
    assert ledger.task("t1").id == "T1"
    assert ledger.task(" T2 ").id == "T2"


def test_ambiguous_and_missing_prefix(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.add_task(make_task("T1"))
    ledger.add_task(make_task("T10"))
    ledger.add_task(make_task("T11"))
    assert ledger.task("T1").id == "T1"  # exact wins
    with pytest.raises(VocrError, match="mehrdeutig"):
        ledger.task("t")
    with pytest.raises(VocrError, match="nicht gefunden"):
        ledger.task("T99")


def test_torn_last_line_is_tolerated(tmp_path):
    ledger = make_ledger(tmp_path)
    ledger.add_task(make_task("T1"))
    with ledger.path.open("a", encoding="utf-8") as handle:
        handle.write('{"id": "E-x", "type": "task_cre')
    assert [t.id for t in ledger.tasks()] == ["T1"]


def test_redaction_of_secrets(tmp_path):
    ledger = make_ledger(tmp_path)
    token = "sk-" + "abcdefghijklmnopqrstuvwxyz123456"
    ledger.append("note", {"text": f"key={token}", "nested": [{"v": token}]})
    raw = ledger.path.read_text(encoding="utf-8")
    assert token not in raw
    assert "[REDACTED]" in raw
    assert redact({"a": [token, 3]}) == {"a": ["[REDACTED]", 3]}


def test_open_clarification(tmp_path):
    ledger = make_ledger(tmp_path)
    assert ledger.open_clarification() is None
    ledger.append("clarification_requested", {"request": "a"})
    assert ledger.open_clarification() == {"request": "a"}
    ledger.append("clarification_requested", {"request": "b"})
    assert ledger.open_clarification() == {"request": "b"}  # latest wins
    ledger.append("vision_created", Vision(request="b", intake=Intake()))
    assert ledger.open_clarification() is None
    ledger.append("clarification_requested", {"request": "c"})
    ledger.append("clarification_closed", {})
    assert ledger.open_clarification() is None


def test_thread_safety(tmp_path):
    ledger = make_ledger(tmp_path)

    def worker(n: int) -> None:
        for i in range(50):
            ledger.append("tick", {"thread": n, "i": i})

    threads = [threading.Thread(target=worker, args=(n,)) for n in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    lines = ledger.path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 400
    for line in lines:
        json.loads(line)
    assert len(ledger.events()) == 400
    assert not ledger.lock_path.exists()
