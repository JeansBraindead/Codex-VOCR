from __future__ import annotations

import vocr
import json
import subprocess
import tomllib
from pathlib import Path

import pytest

from vocr import hosts
from vocr.config import VocrError

ROOT = Path(__file__).resolve().parents[1]
WIN_EXE = r"C:\Users\Some One\.local\bin\vocr.exe"


def make_env(tmp_path: Path, *, which=None, run=None, desktop=True) -> hosts.HostEnv:
    home = tmp_path / "home"
    home.mkdir()
    desktop_dir = home / "Claude"
    if desktop:
        desktop_dir.mkdir()
    return hosts.HostEnv(
        home=home,
        codex_home=home / ".codex",
        claude_home=home / ".claude",
        claude_desktop_dir=desktop_dir,
        which=which or (lambda name: None),
        run=run or (lambda *a, **k: pytest.fail("subprocess not expected")),
        launcher=(WIN_EXE, []),
    )


# ----------------------------------------------------------------- Codex TOML


def test_codex_append_keeps_existing_and_escapes_backslashes(tmp_path):
    env = make_env(tmp_path)
    env.codex_home.mkdir()
    original = 'model = "gpt-5"\n\n[mcp_servers.other]\ncommand = "x"\n'
    env.codex_config.write_text(original, encoding="utf-8")

    result = hosts.codex_install(env)

    assert result.ok
    text = env.codex_config.read_text(encoding="utf-8")
    assert text.startswith(original)
    data = tomllib.loads(text)
    assert data["model"] == "gpt-5"
    assert data["mcp_servers"]["other"]["command"] == "x"
    vocr = data["mcp_servers"]["vocr"]
    assert vocr["command"] == WIN_EXE
    assert vocr["args"] == ["serve-mcp"]
    assert vocr["startup_timeout_sec"] == 30 and vocr["tool_timeout_sec"] == 120
    assert (env.codex_home / "config.toml.vocr-bak").read_text(encoding="utf-8") == original


def test_codex_install_is_idempotent_and_updates_changed_path(tmp_path):
    env = make_env(tmp_path)
    hosts.codex_install(env)
    first = env.codex_config.read_text(encoding="utf-8")
    assert "bereits" in hosts.codex_install(env).message
    assert env.codex_config.read_text(encoding="utf-8") == first

    env.launcher = ("/usr/local/bin/vocr", [])
    assert "aktualisiert" in hosts.codex_install(env).message
    text = env.codex_config.read_text(encoding="utf-8")
    assert text.count("[mcp_servers.vocr]") == 1
    assert tomllib.loads(text)["mcp_servers"]["vocr"]["command"] == "/usr/local/bin/vocr"


def test_codex_remove_drops_table_and_subtables_only(tmp_path):
    env = make_env(tmp_path)
    env.codex_home.mkdir()
    env.codex_config.write_text(
        "[mcp_servers.vocr]\ncommand = 'a'\n\n[mcp_servers.vocr.env]\nX = '1'\n\n"
        "[mcp_servers.other]\ncommand = 'b'\n\n[profiles.fast]\nmodel = 'm'\n",
        encoding="utf-8",
    )
    assert hosts.codex_remove(env).ok
    data = tomllib.loads(env.codex_config.read_text(encoding="utf-8"))
    assert "vocr" not in data["mcp_servers"]
    assert data["mcp_servers"]["other"]["command"] == "b"
    assert data["profiles"]["fast"]["model"] == "m"
    assert hosts.codex_remove(env).message == "nicht eingetragen"


def test_codex_refuses_invalid_toml_and_leaves_it_untouched(tmp_path):
    env = make_env(tmp_path)
    env.codex_home.mkdir()
    env.codex_config.write_text("this is = = not toml\n", encoding="utf-8")
    with pytest.raises(VocrError):
        hosts.codex_install(env)
    assert env.codex_config.read_text(encoding="utf-8") == "this is = = not toml\n"


def test_codex_restores_backup_when_result_invalid(tmp_path, monkeypatch):
    env = make_env(tmp_path)
    env.codex_home.mkdir()
    env.codex_config.write_text("a = 1\n", encoding="utf-8")
    monkeypatch.setattr(hosts, "toml_block", lambda *a, **k: "[broken\n")
    with pytest.raises(VocrError, match="wiederhergestellt"):
        hosts.codex_install(env)
    assert env.codex_config.read_text(encoding="utf-8") == "a = 1\n"


def test_toml_string_with_single_quote_falls_back_to_basic_string():
    value = r"C:\O'Brien\vocr.exe"
    assert tomllib.loads(f"x = {hosts._toml_string(value)}")["x"] == value


def test_python_module_launcher_form(tmp_path):
    env = make_env(tmp_path)
    env.launcher = (r"C:\Python312\python.exe", ["-m", "vocr"])
    hosts.codex_install(env)
    entry = tomllib.loads(env.codex_config.read_text(encoding="utf-8"))["mcp_servers"]["vocr"]
    assert entry["args"] == ["-m", "vocr", "serve-mcp"]


def test_resolve_launcher_prefers_path_lookup(tmp_path):
    exe = tmp_path / "vocr.exe"
    exe.write_text("")
    command, prefix = hosts.resolve_launcher(lambda name: str(exe))
    assert Path(command) == exe.resolve() and prefix == []


# ----------------------------------------------------------------- Claude Desktop


def test_claude_desktop_merge_preserves_other_servers(tmp_path):
    env = make_env(tmp_path)
    config = env.desktop_config
    config.write_text(json.dumps({"mcpServers": {"other": {"command": "o"}}, "theme": "dark"}), encoding="utf-8")

    assert hosts.claude_desktop_install(env).ok
    data = json.loads(config.read_text(encoding="utf-8"))
    assert data["theme"] == "dark"
    assert data["mcpServers"]["other"] == {"command": "o"}
    assert data["mcpServers"]["vocr"] == {"command": WIN_EXE, "args": ["serve-mcp"]}
    assert "bereits" in hosts.claude_desktop_install(env).message

    assert hosts.claude_desktop_remove(env).ok
    data = json.loads(config.read_text(encoding="utf-8"))
    assert "vocr" not in data["mcpServers"] and "other" in data["mcpServers"]


def test_claude_desktop_skipped_when_folder_missing(tmp_path):
    env = make_env(tmp_path, desktop=False)
    assert not hosts.claude_desktop_install(env).ok
    assert not env.desktop_config.exists()


# ----------------------------------------------------------------- Claude Code


def test_claude_code_add_and_already_exists(tmp_path):
    calls = []

    registered = {"cmd": None}

    def run(cmd, **kwargs):
        calls.append(cmd)
        if cmd[1:3] == ["mcp", "get"]:
            return subprocess.CompletedProcess(cmd, 0, f"vocr:\n  Command: {registered['cmd']}\n", "")
        if cmd[1:3] == ["mcp", "remove"]:
            registered["cmd"] = None
            return subprocess.CompletedProcess(cmd, 0, "Removed", "")
        if registered["cmd"] is None:
            registered["cmd"] = cmd[cmd.index("--") + 1]
            return subprocess.CompletedProcess(cmd, 0, "Added", "")
        return subprocess.CompletedProcess(cmd, 1, "", "MCP server vocr already exists in user config")

    env = make_env(tmp_path, which=lambda name: "/bin/claude" if name == "claude" else None, run=run)
    assert hosts.claude_code_install(env).ok
    assert calls[0] == ["/bin/claude", "mcp", "add", "--scope", "user", "vocr", "--", WIN_EXE, "serve-mcp"]
    assert hosts.claude_code_install(env).message == "bereits eingetragen (scope user)"
    registered["cmd"] = "C:/old/vocr.exe"  # stale path from an older install
    result = hosts.claude_code_install(env)
    assert result.ok and "ersetzt" in result.message and registered["cmd"] == WIN_EXE


def test_claude_code_missing_cli(tmp_path):
    env = make_env(tmp_path)
    assert not hosts.claude_code_install(env).ok


# ----------------------------------------------------------------- skills, selection


def test_skill_copy_and_remove(tmp_path):
    env = make_env(tmp_path)
    results = hosts.install(env, ["codex"])
    assert all(r.ok for r in results), results
    target = env.codex_home / "skills" / "vocr" / "SKILL.md"
    assert target.read_text(encoding="utf-8") == hosts.bundled_skill()
    assert not (env.claude_home / "skills").exists()
    hosts.remove(env, ["codex"])
    assert not target.exists()


def test_selection_detects_and_respects_flags(tmp_path):
    env = make_env(tmp_path)
    assert hosts.select_hosts(env, {}) == ["claude_desktop"]
    env.codex_home.mkdir()
    assert hosts.select_hosts(env, {"claude_desktop": False}) == ["codex"]
    assert hosts.select_hosts(env, {"claude_code": True}) == ["codex", "claude_code", "claude_desktop"]


def test_status_reports_registration(tmp_path):
    env = make_env(tmp_path)
    hosts.install(env, ["codex", "claude_desktop"])
    by_host = {r.host: r for r in hosts.status(env, ["codex", "claude_desktop"]) if "Skill" not in r.message}
    assert by_host["codex"].ok and WIN_EXE in by_host["codex"].message
    assert by_host["claude_desktop"].ok


# ----------------------------------------------------------------- project scope


def test_project_scope_install_remove(tmp_path):
    project = tmp_path / "proj"
    project.mkdir()
    (project / "AGENTS.md").write_text("# Regeln\n\nBestehend.\n", encoding="utf-8")
    env = hosts.HostEnv.for_project(project, home=tmp_path)
    env.launcher = (WIN_EXE, [])
    env.which = lambda name: pytest.fail("project scope must not call CLIs")

    selected = hosts.select_hosts(env, {})
    assert selected == ["codex", "claude_code"]
    results = hosts.install(env, selected)
    assert all(r.ok for r in results), results

    codex = tomllib.loads((project / ".codex" / "config.toml").read_text(encoding="utf-8"))["mcp_servers"]["vocr"]
    assert codex["env"] == {"VOCR_REPO": str(project.resolve())}
    mcp = json.loads((project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]["vocr"]
    assert mcp == {"command": WIN_EXE, "args": ["serve-mcp"], "env": {"VOCR_REPO": str(project.resolve())}}
    assert (project / ".codex" / "skills" / "vocr" / "SKILL.md").exists()
    assert (project / ".claude" / "skills" / "vocr" / "SKILL.md").exists()
    agents = (project / "AGENTS.md").read_text(encoding="utf-8")
    assert agents.startswith("# Regeln\n\nBestehend.\n")
    assert agents.count(hosts.AGENTS_START) == 1

    hosts.install(env, selected)  # idempotent
    assert (project / "AGENTS.md").read_text(encoding="utf-8") == agents
    assert (project / ".codex" / "config.toml").read_text(encoding="utf-8").count("[mcp_servers.vocr]") == 1

    results = hosts.remove(env, selected)
    assert all(r.ok for r in results), results
    assert (project / "AGENTS.md").read_text(encoding="utf-8") == "# Regeln\n\nBestehend.\n"
    assert "vocr" not in json.loads((project / ".mcp.json").read_text(encoding="utf-8"))["mcpServers"]
    assert not (project / ".claude" / "skills" / "vocr" / "SKILL.md").exists()


def test_project_agents_md_created_when_missing(tmp_path):
    result = hosts.agents_install(tmp_path)
    assert result.ok
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == hosts.AGENTS_SECTION
    hosts.agents_remove(tmp_path)
    assert (tmp_path / "AGENTS.md").read_text(encoding="utf-8") == ""


# ----------------------------------------------------------------- plugin packaging


def test_plugin_skill_copy_is_identical():
    bundled = (ROOT / "src" / "vocr" / "skill" / "SKILL.md").read_bytes()
    assert (ROOT / "plugin" / "vocr" / "skills" / "vocr" / "SKILL.md").read_bytes() == bundled
    assert bundled.startswith(b"---\nname: vocr\n")


def test_plugin_manifests_are_consistent():
    files = [
        "plugin/vocr/plugin.json",
        "plugin/vocr/.codex-plugin/plugin.json",
        "plugin/vocr/.claude-plugin/plugin.json",
        "plugin/vocr/.mcp.json",
        "plugin/vocr/mcp.json",
        ".agents/plugins/marketplace.json",
        ".claude-plugin/marketplace.json",
    ]
    data = {f: json.loads((ROOT / f).read_text(encoding="utf-8")) for f in files}
    for f in files[:3]:
        assert data[f]["name"] == "vocr" and data[f]["version"] == vocr.__version__
    for f in ("plugin/vocr/.mcp.json", "plugin/vocr/mcp.json"):
        assert data[f]["mcpServers"]["vocr"]["args"] == ["serve-mcp"]


# ----------------------------------------------------------------- update helpers


def test_update_commands_and_flags():
    assert hosts.update_commands("uv", "vocr", ["codex"])[0] == ["uv", "tool", "upgrade", "vocr"]
    cmds = hosts.update_commands("uv", "vocr", ["codex"], ref="dev")
    assert cmds[0] == cmds[1]  # a chosen ref is reinstalled directly, upgrade would ignore it
    assert cmds[1][-1] == "git+https://github.com/JeansBraindead/Codex-VOCR@dev"
    assert cmds[2] == ["vocr", "hosts", "install", "--codex", "--no-claude-code", "--no-claude-desktop"]
    assert hosts.update_commands("uv", "vocr", [])[2] == []
    script = hosts.windows_update_script(hosts.update_commands("uv", "vocr", ["codex"]))
    assert "uv tool upgrade vocr || uv tool install" in script and "hosts install --codex" in script


def test_uv_tool_install_requires_running_from_tool_dir(tmp_path):
    def run(cmd, **kwargs):
        out = str(tmp_path) if cmd[-1] == "dir" else "vocr v0.2.0\n- vocr.exe\n"
        return subprocess.CompletedProcess(cmd, 0, out, "")

    assert hosts.uv_tool_install(lambda n: "uv", run) is None  # sys.prefix is the dev venv, not tmp_path
    assert hosts.uv_tool_install(lambda n: None, run) is None


def test_registered_hosts(tmp_path):
    env = make_env(tmp_path)
    hosts.install(env, ["codex"])
    assert hosts.registered_hosts(env) == ["codex"]
