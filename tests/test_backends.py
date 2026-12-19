from __future__ import annotations

import json
from pathlib import Path

from vocr import backends
from vocr.config import Settings


def test_claude_command_isolates_mcp_and_trims_tools(monkeypatch) -> None:
    monkeypatch.setattr("vocr.backends.shutil.which", lambda name: "/usr/bin/claude")
    backend = backends.ClaudeBackend(Settings(provider="claude", load_project_docs=True))
    write_cmd = backend.build_command("write")
    assert "--strict-mcp-config" in write_cmd
    assert "--no-session-persistence" in write_cmd
    assert "--tools" in write_cmd
    assert "--setting-sources" not in write_cmd

    backend_nodocs = backends.ClaudeBackend(Settings(provider="claude", load_project_docs=False))
    nodocs_cmd = backend_nodocs.build_command("write")
    idx = nodocs_cmd.index("--setting-sources")
    assert nodocs_cmd[idx + 1] == ""

    read_cmd = backend.build_command("read")
    assert read_cmd[read_cmd.index("--tools") + 1] == backends.ClaudeBackend.READ_TOOLS
    assert "--strict-mcp-config" in read_cmd


def test_claude_role_model_and_effort(monkeypatch) -> None:
    monkeypatch.setattr("vocr.backends.shutil.which", lambda name: "/usr/bin/claude")
    settings = Settings(
        provider="claude",
        reviewer="claude",
        claude_model="sonnet",
        planner_model="haiku",
        planner_effort="low",
        reviewer_model="opus",
        reviewer_effort="high",
    )
    planner = backends.planner_backend(settings)
    cmd = planner.build_command("read")
    assert cmd[cmd.index("--model") + 1] == "haiku"
    assert cmd[cmd.index("--effort") + 1] == "low"

    reviewer = backends.reviewer_backend(settings)
    rcmd = reviewer.build_command("read")
    assert rcmd[rcmd.index("--model") + 1] == "opus"
    assert rcmd[rcmd.index("--effort") + 1] == "high"


def test_codex_command_disables_only_mcp_servers(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr("vocr.backends.shutil.which", lambda name: "/usr/bin/codex")
    monkeypatch.setattr("vocr.backends._codex_help", lambda exe: "--sandbox -c, --config --color --json --output-last-message")
    settings = Settings(provider="codex", planner_effort="low", planner_model="o4-mini")
    planner = backends.planner_backend(settings)
    cmd = planner.build_command(tmp_path, "read", tmp_path / "last.txt")
    assert "--ignore-user-config" not in cmd
    assert "mcp_servers={}" in cmd
    assert "model_reasoning_effort=low" in cmd
    assert cmd[cmd.index("--model") + 1] == "o4-mini"

    # Without -c in help text, omit -c flags cleanly.
    monkeypatch.setattr("vocr.backends._codex_help", lambda exe: "--sandbox --json")
    worker = backends.worker_backend(Settings(provider="codex"))
    wcmd = worker.build_command(tmp_path, "write", tmp_path / "last.txt")
    assert "-c" not in wcmd


def test_parse_claude_output_tolerates_stray_braces() -> None:
    payload = {
        "type": "result",
        "result": "ok",
        "is_error": False,
        "usage": {"input_tokens": 100, "cache_read_input_tokens": 50, "output_tokens": 12},
        "total_cost_usd": 0.01,
    }
    raw = "warning {not json}\n" + json.dumps(payload) + "\ntrailing {junk}"
    text, usage, is_error = backends.parse_claude_output(raw)
    assert text == "ok"
    assert is_error is False
    assert usage is not None
    assert usage.input_tokens == 150
    assert usage.cached_input_tokens == 50
    assert usage.output_tokens == 12
