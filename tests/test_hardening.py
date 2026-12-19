"""Regression tests for process-safety findings (renames, unicode paths, locks, ...)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from tests.test_e2e import FakeBackend, fake_backends, git, invoke, repo, structured  # noqa: F401
from vocr import gitops, runner, visionary
from vocr.config import VocrError
from vocr.ctx import Ctx
from vocr.models import Intake, TaskStatus


def test_rename_into_scope_is_caught(repo: Path) -> None:
    def sneaky(cwd: Path) -> int:
        subprocess.run(["git", "mv", "docs/guide.md", "src/guide.md"], cwd=cwd, check=True)
        (cwd / "src" / "feature.py").write_text("def feature():\n    return 42\n", encoding="utf-8")
        return 0

    FakeBackend.write_plan = [sneaky]
    import os

    os.environ["VOCR_MAX_RETRIES"] = "0"
    try:
        assert invoke("vision", structured(), "--yes").exit_code == 0
    finally:
        del os.environ["VOCR_MAX_RETRIES"]
    review = Ctx.load().ledger.last_review("T1")
    assert any("docs/guide.md" in issue for issue in review.gate_issues)


def test_unicode_filename_in_scope(repo: Path) -> None:
    def umlaut(cwd: Path) -> int:
        (cwd / "src" / "größe.py").write_text("X = 1\n", encoding="utf-8")
        return 0

    FakeBackend.write_plan = [umlaut]
    assert invoke("vision", structured(verification="keine"), "--yes").exit_code == 0
    task = Ctx.load().ledger.task("T1")
    assert task.status == TaskStatus.accepted, Ctx.load().ledger.last_review("T1").gate_issues


def test_check_artefacts_never_committed(repo: Path) -> None:
    (repo / "check.py").write_text(
        "import pathlib, sys\npathlib.Path('coverage.xml').write_text('x')\n"
        "sys.exit(0 if pathlib.Path('src/feature.py').exists() else 1)\n",
        encoding="utf-8",
    )
    git(repo, "commit", "-qam", "artefact check")
    assert invoke("vision", structured(), "--yes").exit_code == 0
    task = Ctx.load().ledger.task("T1")
    assert task.status == TaskStatus.accepted
    assert "coverage.xml" not in gitops.changed_files(Path(task.worktree), task.base_ref)


def test_remove_worktree_refuses_foreign_folder(repo: Path, tmp_path: Path) -> None:
    victim = tmp_path / "precious"
    victim.mkdir()
    (victim / "keep.txt").write_text("x", encoding="utf-8")
    ctx = Ctx.load()
    with pytest.raises(VocrError, match="Verweigert"):
        gitops.remove_worktree(ctx.paths.root, victim, None, delete_branch=False, worktrees_root=ctx.paths.worktrees)
    assert (victim / "keep.txt").exists()


def test_run_lock_is_exclusive_across_processes(repo: Path) -> None:
    ctx = Ctx.load()
    holder = subprocess.Popen(
        [sys.executable, "-c", "import time; from vocr import runner; from vocr.ctx import Ctx\n"
         "with runner.RunLock(Ctx.load()):\n    print('locked', flush=True); time.sleep(30)"],
        cwd=repo,
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert holder.stdout.readline().strip() == "locked"
        assert runner.active_run_pid(ctx)  # pid may be the venv launcher's child on Windows
        with pytest.raises(VocrError, match="laeuft bereits"):
            with runner.RunLock(ctx):
                pass
        with pytest.raises(VocrError, match="laeuft gerade"):
            runner.clean(ctx)
    finally:
        from vocr.backends import _kill_tree

        _kill_tree(holder)  # venv python on Windows is a launcher: kill the whole tree
        holder.wait()
        import time

        time.sleep(0.5)
    assert runner.active_run_pid(ctx) is None  # lock released by the OS when the holder died
    with runner.RunLock(ctx):
        pass


def test_prose_is_not_a_section() -> None:
    sections = visionary.parse_sections("Ich will, dass die tests: sollen gruen sein und mehr")
    assert "verification" not in sections
    sections = visionary.parse_sections("Ziel: X.\nTests: python -m pytest")
    assert sections["verification"] == "python -m pytest"


def test_model_never_sets_bounds_and_keeps_ambiguity_questions(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from vocr import prompts

    def fake_structured(backend, prompt, model, **kwargs):
        return prompts.IntakeAnswer(
            intake=Intake(goal="G", scope="src/", acceptance="A", verification="keine", non_goals="N", bounds="bis review"),
            questions=[prompts.Question(topic="goal", question="Meinst du X oder Y?")],
        )

    monkeypatch.setattr(visionary, "run_structured", fake_structured)
    result = visionary.clarify(Ctx.load(), "mach das ding besser")
    assert result.intake.bounds == ""
    assert any("X oder Y" in q.question for q in result.questions)
    assert set(result.derived) == {"goal", "scope", "acceptance", "verification", "non_goals"}
    assert not result.ready


def test_explicit_task_ids_respect_dependencies(repo: Path) -> None:
    request = structured("Tasks: A @ src/**; B @ src/**")
    assert invoke("vision", request, "--plan-only", "--yes").exit_code == 0
    with pytest.raises(VocrError, match="wartet auf T1"):
        runner.select_runnable(Ctx.load(), ["T2"], retry=False)


def test_check_that_commits_is_a_gate_failure(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    (repo / "check.py").write_text(
        "import subprocess, pathlib\npathlib.Path('src/auto.py').write_text('y=2')\n"
        "subprocess.run(['git','add','-A']); subprocess.run(['git','-c','user.name=a','-c','user.email=a@b','commit','-qm','autofix'])\n",
        encoding="utf-8",
    )
    git(repo, "commit", "-qam", "committing check")
    monkeypatch.setenv("VOCR_MAX_RETRIES", "0")
    assert invoke("vision", structured(), "--yes").exit_code == 0
    review = Ctx.load().ledger.last_review("T1")
    assert any("selbst committet" in issue for issue in review.gate_issues)


def test_run_allowed_respects_negation():
    from vocr.models import Intake

    for text in ("keine Worker starten, nur anschauen", "nicht ausfuehren", "no go", "Kategorie egal", "nur planen"):
        assert not Intake(bounds=text).run_allowed(), text
    for text in ("bis Review", "go", "umsetzen bis Review, nicht pushen", "Worker starten, max 2 Retries"):
        assert Intake(bounds=text).run_allowed(), text


def test_torn_ledger_line_does_not_swallow_next_event(tmp_path):
    from vocr.ledger import Ledger

    path = tmp_path / "ledger.jsonl"
    ledger = Ledger(path)
    ledger.append("note", {"a": 1})
    with path.open("a", encoding="utf-8") as handle:
        handle.write('{"type": "torn"')
    ledger.append("note", {"b": 2})
    assert [e.payload for e in Ledger(path).events()] == [{"a": 1}, {"b": 2}]


def test_stop_flag_kills_running_process(tmp_path):
    import sys
    import threading

    from vocr import backends

    backends.STOP.clear()
    timer = threading.Timer(1.0, backends.STOP.set)
    timer.start()
    try:
        code, out, timed_out, seconds = backends.run_process(
            [sys.executable, "-c", "import time; time.sleep(60)"], cwd=tmp_path, stdin_text="", timeout=120
        )
    finally:
        timer.cancel()
        backends.STOP.clear()
    assert code == 130 and not timed_out and seconds < 30


def test_mcp_negotiates_version_and_annotates_tools():
    from vocr import mcp_server

    init = mcp_server.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "1999-01-01"}})
    assert init["result"]["protocolVersion"] == mcp_server.PROTOCOL_VERSION
    assert init["result"]["instructions"]
    tools = {t["name"]: t for t in mcp_server.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]}
    assert tools["vocr_status"]["annotations"]["readOnlyHint"] is True
    assert tools["vocr_promote"]["annotations"]["destructiveHint"] is True
    bad = mcp_server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "nope"}})
    assert bad["error"]["code"] == -32602


def test_environment_failure_blocks_instead_of_retrying():
    from vocr.models import CheckResult, Decision, Review
    from vocr.runner import environment_failure

    missing = CheckResult(command="pytest", status="failed", output="'pytest' is not recognized as an internal or external command")
    review = Review(task_id="T1", attempt=1, decision=Decision.needs_changes, summary="", gate_issues=["Check failed: `pytest`"], checks=[missing])
    assert environment_failure(review, []) == "`pytest`"
    red = CheckResult(command="pytest", status="failed", output="1 failed: test_x")
    first = Review(task_id="T1", attempt=1, decision=Decision.needs_changes, summary="", gate_issues=["Check failed: `pytest`"], checks=[red])
    assert environment_failure(first, [red]) is None  # the task may be meant to fix it
    assert environment_failure(first.model_copy(update={"attempt": 2}), [red]) == "`pytest`"


def test_cost_tiers_and_explicit_overrides(monkeypatch):
    from vocr import backends
    from vocr.config import Settings

    monkeypatch.setattr(backends, "_claude_help", lambda exe: "--effort (low, medium, high, xhigh, max) fable")
    assert backends.tier_choice(Settings(), "worker", "claude") == ("", "")
    assert backends.tier_choice(Settings(cost_mode="sparsam"), "planner", "claude") == ("haiku", "low")
    assert backends.tier_choice(Settings(cost_mode="sparsam"), "reviewer", "codex") == ("", "medium")
    assert backends.tier_choice(Settings(cost_mode="sparsam"), "worker", "claude", escalate=True) == ("", "")
    assert backends.tier_choice(Settings(cost_mode="max"), "worker", "claude") == ("fable", "max")
    explicit = Settings(cost_mode="max", worker_model="sonnet", worker_effort="low")
    assert backends.tier_choice(explicit, "worker", "claude") == ("sonnet", "low")
    monkeypatch.setattr(backends, "_claude_help", lambda exe: "")
    assert backends.tier_choice(Settings(cost_mode="max"), "worker", "claude") == ("opus", "high")


def test_strict_schema_closes_objects():
    from vocr.backends import strict_schema
    from vocr.prompts import ReviewAnswer

    schema = strict_schema(ReviewAnswer.model_json_schema())
    finding = schema["$defs"]["Finding"]
    assert finding["additionalProperties"] is False and set(finding["required"]) == set(finding["properties"])
    assert "default" not in str(schema)


def test_codex_falls_back_to_app_bundled_binary(monkeypatch, tmp_path):
    from vocr import backends
    from vocr.config import Settings

    exe = tmp_path / "codex.exe"
    exe.write_text("", encoding="utf-8")
    monkeypatch.setattr(backends.shutil, "which", lambda name: None)
    monkeypatch.setattr(backends, "_BUNDLED", [str(exe)])
    assert backends.CodexBackend(Settings()).executable == str(exe)
    assert backends.CodexBackend(Settings(codex_command="C:/missing/codex.cmd")).executable is None  # explicit path is respected
