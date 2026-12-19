from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests.test_e2e import FakeBackend, fake_backends, invoke, repo, structured, write_feature  # noqa: F401
from vocr import guards, mcp_server, prompts, runner
from vocr.ctx import Ctx
from vocr.models import BackendResult, TaskStatus, Usage, WorkerStatus


def test_parse_worker_report() -> None:
    r = runner.parse_worker_report(
        'Done!\nVOCR_RESULT {"status": "needs_info", "summary": "unclear", "questions": ["A or B?"], "notes": ["saw x"]}'
    )
    assert r is not None
    assert r.status == WorkerStatus.needs_info
    assert r.questions == ["A or B?"]
    assert r.notes == ["saw x"]

    fenced = runner.parse_worker_report('VOCR_RESULT\n```json\n{"status": "blocked", "summary": "no"}\n```')
    assert fenced is not None and fenced.status == WorkerStatus.blocked
    assert runner.parse_worker_report("plain text without json") is None
    assert runner.parse_worker_report('{"unrelated": 1}') is None


def test_inline_prompt_preserves_cached_prefix_and_files_mode(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    seen_prompts: list[str] = []
    orig_run = FakeBackend.run

    def spy_run(self, prompt, *, cwd, mode, timeout, on_line=None):
        if mode == "write":
            seen_prompts.append(prompt)
        return orig_run(self, prompt, cwd=cwd, mode=mode, timeout=timeout, on_line=on_line)

    monkeypatch.setattr(FakeBackend, "run", spy_run)
    assert invoke("vision", structured(), "--yes").exit_code == 0
    assert seen_prompts[0].startswith(prompts.WORKER_PROMPT)
    assert "INLINE HANDOFF" in seen_prompts[0]
    assert "<VOCR_UNTRUSTED_CONTEXT>" in seen_prompts[0]
    # Handoff files still exist on disk as source of truth.
    task = Ctx.load().ledger.task("T1")
    assert (Path(task.worktree) / ".vocr" / "VOCR_TASK.json").exists()

    assert invoke("promote", "T1", "--yes").exit_code == 0  # overlapping open tasks wait for promote
    seen_prompts.clear()
    monkeypatch.setenv("VOCR_PROMPT_MODE", "files")
    assert invoke("vision", structured("Tasks: B @ src/**"), "--yes").exit_code == 0
    assert seen_prompts[-1] == prompts.WORKER_PROMPT


def test_worker_blocked_stops_without_retries(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orig_run = FakeBackend.run

    def blocked_run(self, prompt, *, cwd, mode, timeout, on_line=None):
        if mode == "write":
            return BackendResult(
                backend="codex",
                exit_code=0,
                text='VOCR_RESULT {"status": "blocked", "summary": "impossible in scope", "questions": ["Allow lib/?"]}',
                usage=Usage(input_tokens=100, output_tokens=10),
            )
        return orig_run(self, prompt, cwd=cwd, mode=mode, timeout=timeout, on_line=on_line)

    monkeypatch.setattr(FakeBackend, "run", blocked_run)
    assert invoke("vision", structured(), "--yes").exit_code == 0
    ctx = Ctx.load()
    task = ctx.ledger.task("T1")
    assert task.status == TaskStatus.blocked
    assert task.attempts == 1  # no wasted retries
    assert ctx.ledger.worker_reports("T1")[0]["status"] == "blocked"
    assert ctx.ledger.last_review("T1").questions == ["Allow lib/?"]
    assert "Allow lib/?" in invoke("show", "T1").output
    status = json.loads(mcp_server.call_tool("vocr_status", {"repo_path": str(repo)})["content"][0]["text"])
    assert status["tasks"][0]["last_review"]["questions"] == ["Allow lib/?"]


def test_worker_blocked_with_changes_still_goes_through_gates(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """'Could not run the checks myself' must not stop work VOCR verifies itself."""
    orig_run = FakeBackend.run

    def blocked_after_work(self, prompt, *, cwd, mode, timeout, on_line=None):
        result = orig_run(self, prompt, cwd=cwd, mode=mode, timeout=timeout, on_line=on_line)
        if mode == "write":
            result.text = 'VOCR_RESULT {"status": "blocked", "summary": "done, but Bash is disabled so checks not run"}'
        return result

    monkeypatch.setattr(FakeBackend, "run", blocked_after_work)
    assert invoke("vision", structured(), "--yes").exit_code == 0
    assert Ctx.load().ledger.task("T1").status == TaskStatus.accepted


def test_hint_names_blocked_dependency(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from vocr.models import Task

    tasks = [
        Task(id="T1", vision_id="V", title="a", summary="a", scope=["src/a.py"], status=TaskStatus.blocked),
        Task(id="T2", vision_id="V", title="b", summary="b", scope=["src/a.py"], depends_on=["T1"]),
    ]
    hint = runner.parallel_hint(Ctx.load(), tasks)
    assert "T1" in hint and "vocr abort T1" in hint


def test_needs_info_escalates_when_unresolved(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orig_run = FakeBackend.run
    resolver_calls = 0

    def needs_info_run(self, prompt, *, cwd, mode, timeout, on_line=None):
        nonlocal resolver_calls
        if mode == "write":
            return BackendResult(
                backend="codex",
                exit_code=0,
                text='VOCR_RESULT {"status": "needs_info", "summary": "need format", "questions": ["JSON or YAML?"]}',
                usage=Usage(input_tokens=100, output_tokens=10),
            )
        if "VOCR-Klaerungspruefer" in prompt:
            resolver_calls += 1
            return BackendResult(
                backend="codex",
                exit_code=0,
                text=json.dumps({"answers": [], "remaining_questions": ["JSON or YAML?"]}),
                usage=Usage(input_tokens=50, output_tokens=10),
            )
        return orig_run(self, prompt, cwd=cwd, mode=mode, timeout=timeout, on_line=on_line)

    monkeypatch.setattr(FakeBackend, "run", needs_info_run)
    assert invoke("vision", structured(), "--yes").exit_code == 0
    ctx = Ctx.load()
    assert resolver_calls == 1
    assert ctx.ledger.task("T1").status == TaskStatus.blocked
    assert ctx.ledger.task("T1").attempts == 1
    assert ctx.ledger.last_review("T1").questions == ["JSON or YAML?"]
    assert any(e.type == "questions_escalated" for e in ctx.ledger.events())


def test_needs_info_resolves_autonomously_with_evidence(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orig_run = FakeBackend.run
    worker_calls = 0

    def resolving_run(self, prompt, *, cwd, mode, timeout, on_line=None):
        nonlocal worker_calls
        if mode == "write":
            worker_calls += 1
            if worker_calls == 1:
                return BackendResult(
                    backend="codex",
                    exit_code=0,
                    text='VOCR_RESULT {"status": "needs_info", "summary": "where is main?", "questions": ["Which file defines main?"]}',
                    usage=Usage(input_tokens=100, output_tokens=10),
                )
            contract = json.loads((Path(cwd) / ".vocr" / "VOCR_TASK.json").read_text(encoding="utf-8"))
            assert any("src/app.py" in line for line in contract["feedback"])
            write_feature(Path(cwd))
            return BackendResult(
                backend="codex",
                exit_code=0,
                text='VOCR_RESULT {"status": "done", "summary": "implemented feature"}',
                usage=Usage(input_tokens=100, output_tokens=10),
            )
        if "VOCR-Klaerungspruefer" in prompt:
            return BackendResult(
                backend="codex",
                exit_code=0,
                text=json.dumps({
                    "answers": [{
                        "question": "Which file defines main?",
                        "answer": "src/app.py defines main().",
                        "evidence": "src/app.py:1",
                        "resolved": True,
                    }],
                    "remaining_questions": [],
                }),
                usage=Usage(input_tokens=50, output_tokens=10),
            )
        return orig_run(self, prompt, cwd=cwd, mode=mode, timeout=timeout, on_line=on_line)

    monkeypatch.setattr(FakeBackend, "run", resolving_run)
    assert invoke("vision", structured(), "--yes").exit_code == 0
    ctx = Ctx.load()
    assert worker_calls == 2
    assert ctx.ledger.task("T1").status == TaskStatus.accepted
    assert any(e.type == "questions_resolved" for e in ctx.ledger.events())


def test_review_wires_gitleaks(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Path, str | None]] = []

    def fake_gitleaks(repo_dir: Path, log_opts: str | None = None):
        calls.append((repo_dir, log_opts))
        return ["Moegliches Secret (gitleaks:test-rule) in src/feature.py:1"]

    monkeypatch.setattr(guards, "scan_with_gitleaks", fake_gitleaks)
    monkeypatch.setenv("VOCR_MAX_RETRIES", "0")
    assert invoke("vision", structured(), "--yes").exit_code == 0
    assert calls and calls[0][1] and ".." in calls[0][1]
    review = Ctx.load().ledger.last_review("T1")
    assert any("gitleaks:test-rule" in issue for issue in review.gate_issues)


def test_token_budget_stops_retries(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    orig_run = FakeBackend.run
    worker_calls = 0

    def expensive_run(self, prompt, *, cwd, mode, timeout, on_line=None):
        nonlocal worker_calls
        if mode == "write":
            worker_calls += 1
            write_feature(Path(cwd))
            return BackendResult(
                backend="codex",
                exit_code=0,
                text="done",
                usage=Usage(input_tokens=5000, output_tokens=100),
            )
        return orig_run(self, prompt, cwd=cwd, mode=mode, timeout=timeout, on_line=on_line)

    monkeypatch.setattr(FakeBackend, "run", expensive_run)
    FakeBackend.review_decisions = ["needs_changes", "needs_changes", "accepted"]
    monkeypatch.setenv("VOCR_TOKEN_BUDGET_FACTOR", "2.0")
    assert invoke("vision", structured(), "--plan-only", "--yes").exit_code == 0
    ctx = Ctx.load()
    # Seed historical median = 100 tokens across 2 runs.
    ctx.ledger.record_usage(task_id="T0", role="worker", backend="codex", usage=Usage(input_tokens=100, output_tokens=0), seconds=1.0)
    ctx.ledger.record_usage(task_id="T0", role="worker", backend="codex", usage=Usage(input_tokens=100, output_tokens=0), seconds=1.0)
    assert invoke("run").exit_code == 0
    assert worker_calls == 1
    assert ctx.ledger.task("T1").status == TaskStatus.needs_changes
    assert any(e.type == "budget_stopped" for e in ctx.ledger.events())
