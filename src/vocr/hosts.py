"""Register the VOCR MCP server (and the VOCR skill) with host apps.

User scope (default):
- Codex (app + CLI share `$CODEX_HOME/config.toml`, default `~/.codex`):
  a `[mcp_servers.vocr]` table, edited as plain text and validated with tomllib.
- Claude Code: `claude mcp add --scope user vocr -- <vocr> serve-mcp`.
- Claude Desktop: `mcpServers.vocr` in `claude_desktop_config.json`, only if
  the Claude folder exists.

Project scope (`--project PATH`, to add VOCR to an existing project later):
- `<project>/.codex/config.toml` (same table, plus `env.VOCR_REPO`),
- `<project>/.mcp.json` (Claude Code project scope),
- skills under `<project>/.codex/skills` and `<project>/.claude/skills`,
- a marked VOCR section in `<project>/AGENTS.md`.

Every config edit is idempotent and writes a `.vocr-bak` backup first. A
result that does not parse is rolled back. Nothing here reads or prints
credentials; only VOCR's own launcher path (and the project path) is written.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Callable

from vocr.config import VocrError

SERVER_NAME = "vocr"
TOML_HEADER = f"mcp_servers.{SERVER_NAME}"
BACKUP_SUFFIX = ".vocr-bak"
CLAUDE_TIMEOUT = 60
AGENTS_START = "<!-- vocr:start -->"
AGENTS_END = "<!-- vocr:end -->"
AGENTS_SECTION = f"""{AGENTS_START}
## VOCR

Implementierungsauftraege in diesem Projekt laufen ueber VOCR
(Vision / Organize / Code / Review), nicht ueber direkte Datei-Edits:

- Nutze die MCP-Tools `vocr_vision`, `vocr_run`, `vocr_status`, `vocr_log`,
  `vocr_diff` und `vocr_promote` mit `repo_path` = absoluter Projektpfad
  (Skill `vocr`). In der Shell: `vocr vision "..."`.
- Klaere Ziel, Arbeitsbereich, Akzeptanzkriterien, Verifikation, Nicht-Ziele und
  Ausfuehrungsgrenzen in den Worten des Users; erfinde nichts.
- `vocr_run` und `vocr_promote` nur mit ausdruecklicher Zustimmung des Users.
{AGENTS_END}
"""

HOSTS = ("codex", "claude_code", "claude_desktop")
HOST_LABELS = {"codex": "Codex (App + CLI)", "claude_code": "Claude Code", "claude_desktop": "Claude Desktop"}


@dataclass
class HostResult:
    host: str
    ok: bool
    message: str


@dataclass
class HostEnv:
    """All paths and process hooks, injectable for tests."""

    home: Path
    codex_home: Path
    claude_home: Path
    claude_desktop_dir: Path | None
    project: Path | None = None  # set = project scope
    which: Callable[[str], str | None] = shutil.which
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run
    launcher: tuple[str, list[str]] | None = None  # (command, args before "serve-mcp")

    @classmethod
    def detect(cls, home: Path | None = None) -> "HostEnv":
        home = (home or Path.home()).resolve()
        codex_home = Path(os.environ["CODEX_HOME"]) if os.getenv("CODEX_HOME") else home / ".codex"
        return cls(
            home=home,
            codex_home=codex_home,
            claude_home=home / ".claude",
            claude_desktop_dir=claude_desktop_dir(home),
        )

    @classmethod
    def for_project(cls, project: Path, home: Path | None = None) -> "HostEnv":
        project = project.resolve()
        if not project.is_dir():
            raise VocrError(f"Projektordner {project} existiert nicht.")
        return cls(
            home=(home or Path.home()).resolve(),
            codex_home=project / ".codex",
            claude_home=project / ".claude",
            claude_desktop_dir=None,
            project=project,
        )

    @property
    def codex_config(self) -> Path:
        return self.codex_home / "config.toml"

    @property
    def desktop_config(self) -> Path | None:
        return self.claude_desktop_dir / "claude_desktop_config.json" if self.claude_desktop_dir else None

    @property
    def project_mcp_json(self) -> Path | None:
        return self.project / ".mcp.json" if self.project else None

    def server_command(self) -> tuple[str, list[str]]:
        command, prefix = self.launcher or resolve_launcher(self.which)
        return command, [*prefix, "serve-mcp"]

    def server_env(self) -> dict[str, str]:
        return {"VOCR_REPO": str(self.project)} if self.project else {}


def claude_desktop_dir(home: Path) -> Path | None:
    if sys.platform == "win32":
        appdata = os.getenv("APPDATA")
        return Path(appdata) / "Claude" if appdata else home / "AppData" / "Roaming" / "Claude"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Claude"
    xdg = os.getenv("XDG_CONFIG_HOME")
    return (Path(xdg) if xdg else home / ".config") / "Claude"


def resolve_launcher(which: Callable[[str], str | None] = shutil.which) -> tuple[str, list[str]]:
    """Absolute path of the `vocr` executable, or `python -m vocr` as fallback.

    The running install wins over PATH: an older pip/venv `vocr` earlier on
    PATH must not be registered when the user ran the new one.
    """
    argv0 = Path(sys.argv[0]) if sys.argv and sys.argv[0] else None
    if argv0 and argv0.stem.lower() == "vocr":
        for candidate in (argv0, argv0.with_suffix(".exe")):
            if candidate.is_file():
                return str(candidate.resolve()), []
    found = which("vocr")
    if found:
        return str(Path(found).resolve()), []
    return sys.executable, ["-m", "vocr"]


def bundled_skill() -> str:
    return resources.files("vocr").joinpath("skill/SKILL.md").read_text(encoding="utf-8")


def _backup(path: Path) -> Path | None:
    if not path.exists():
        return None
    backup = path.with_name(path.name + BACKUP_SUFFIX)
    shutil.copy2(path, backup)
    return backup


def _restore(path: Path, backup: Path | None) -> None:
    if backup is not None:
        shutil.copy2(backup, path)
    elif path.exists():
        path.unlink()


def _shown(entry: dict) -> str:
    return " ".join([str(entry.get("command", "?")), *map(str, entry.get("args") or [])])


# --------------------------------------------------------------------------- Codex (TOML, plain text)

_HEADER_RE = re.compile(r"^\s*\[\[?\s*(?P<name>[^\]]+?)\s*\]\]?\s*(#.*)?$")


def _header_name(line: str) -> str | None:
    match = _HEADER_RE.match(line)
    if not match:
        return None
    return ".".join(part.strip().strip("\"'") for part in match.group("name").split("."))


def _is_vocr_header(name: str) -> bool:
    return name == TOML_HEADER or name.startswith(TOML_HEADER + ".")


def _toml_string(value: str) -> str:
    if "'" not in value and "\n" not in value:
        return f"'{value}'"  # literal string: backslashes stay as they are
    return json.dumps(value)  # basic string; JSON escaping is valid TOML here


def toml_block(command: str, args: list[str], env: dict[str, str] | None = None, newline: str = "\n") -> str:
    lines = [
        f"[{TOML_HEADER}]",
        f"command = {_toml_string(command)}",
        "args = [" + ", ".join(_toml_string(a) for a in args) + "]",
        "startup_timeout_sec = 30",
        "tool_timeout_sec = 120",
    ]
    if env:
        lines.append("env = { " + ", ".join(f"{k} = {_toml_string(v)}" for k, v in env.items()) + " }")
    return newline.join(lines) + newline


def toml_without_vocr(text: str) -> str:
    """Drop `[mcp_servers.vocr]` and its subtables up to the next unrelated header."""
    out: list[str] = []
    skipping = False
    for line in text.splitlines(keepends=True):
        name = _header_name(line)
        if name is not None:
            skipping = _is_vocr_header(name)
        if not skipping:
            out.append(line)
    result = "".join(out)
    return re.sub(r"(\r?\n){3,}", lambda m: m.group(1) * 2, result)


def _parse_toml(text: str, path: Path) -> dict:
    try:
        return tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        raise VocrError(f"{path} ist kein gueltiges TOML ({exc}). Bitte zuerst reparieren.") from exc


def _codex_entry(data: dict) -> dict | None:
    entry = (data.get("mcp_servers") or {}).get(SERVER_NAME)
    return entry if isinstance(entry, dict) else None


def codex_install(env: HostEnv) -> HostResult:
    path = env.codex_config
    command, args = env.server_command()
    server_env = env.server_env()
    raw = path.read_bytes().decode("utf-8-sig") if path.exists() else ""
    current = _codex_entry(_parse_toml(raw, path))
    if (
        current
        and current.get("command") == command
        and current.get("args") == args
        and (current.get("env") or {}) == server_env
    ):
        return HostResult("codex", True, f"bereits eingetragen in {path}")
    newline = "\r\n" if "\r\n" in raw else "\n"
    text = toml_without_vocr(raw) if current else raw
    if current and _codex_entry(_parse_toml(text, path)):
        raise VocrError(f"{path}: 'vocr' ist inline definiert. Bitte den Eintrag manuell entfernen.")
    if text and not text.endswith(("\n", "\r\n")):
        text += newline
    if text.strip():
        text += newline
    text += toml_block(command, args, server_env, newline)
    _write_toml(path, text, expect_vocr=True)
    return HostResult("codex", True, f"{'aktualisiert' if current else 'eingetragen'} in {path}")


def codex_remove(env: HostEnv) -> HostResult:
    path = env.codex_config
    if not path.exists():
        return HostResult("codex", True, "nicht eingetragen")
    raw = path.read_bytes().decode("utf-8-sig")
    if not _codex_entry(_parse_toml(raw, path)):
        return HostResult("codex", True, "nicht eingetragen")
    _write_toml(path, toml_without_vocr(raw), expect_vocr=False)
    return HostResult("codex", True, f"entfernt aus {path}")


def _write_toml(path: Path, text: str, *, expect_vocr: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup(path)
    path.write_bytes(text.encode("utf-8"))
    try:
        data = tomllib.loads(path.read_bytes().decode("utf-8-sig"))
        if bool(_codex_entry(data)) != expect_vocr:
            raise ValueError("vocr-Eintrag nicht im erwarteten Zustand")
    except (tomllib.TOMLDecodeError, ValueError) as exc:
        _restore(path, backup)
        raise VocrError(f"{path} waere ungueltig geworden ({exc}); Original wiederhergestellt.") from exc


def codex_status(env: HostEnv) -> HostResult:
    path = env.codex_config
    if not path.exists():
        return HostResult("codex", False, f"keine {path}")
    try:
        entry = _codex_entry(tomllib.loads(path.read_bytes().decode("utf-8-sig")))
    except tomllib.TOMLDecodeError:
        return HostResult("codex", False, f"{path} ist kein gueltiges TOML")
    if not entry:
        return HostResult("codex", False, f"nicht eingetragen ({path})")
    return HostResult("codex", True, f"eingetragen: {_shown(entry)}")


# --------------------------------------------------------------------------- JSON configs (Claude Desktop, project .mcp.json)


def _read_json(path: Path) -> dict:
    if not path.exists() or not path.read_text(encoding="utf-8-sig").strip():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:
        raise VocrError(f"{path} ist kein gueltiges JSON ({exc}). Bitte zuerst reparieren.") from exc
    if not isinstance(data, dict):
        raise VocrError(f"{path} enthaelt kein JSON-Objekt.")
    return data


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    backup = _backup(path)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        json.loads(path.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as exc:  # pragma: no cover - defensive
        _restore(path, backup)
        raise VocrError(f"{path} konnte nicht geschrieben werden; Original wiederhergestellt.") from exc


def json_merge(path: Path, wanted: dict, host: str) -> HostResult:
    data = _read_json(path)
    servers = data.get("mcpServers")
    if servers is None:
        servers = data["mcpServers"] = {}
    if not isinstance(servers, dict):
        raise VocrError(f"{path}: 'mcpServers' ist kein Objekt.")
    if servers.get(SERVER_NAME) == wanted:
        return HostResult(host, True, f"bereits eingetragen in {path}")
    existed = SERVER_NAME in servers
    servers[SERVER_NAME] = wanted
    _write_json(path, data)
    return HostResult(host, True, f"{'aktualisiert' if existed else 'eingetragen'} in {path}")


def json_remove(path: Path | None, host: str) -> HostResult:
    if path is None or not path.exists():
        return HostResult(host, True, "nicht eingetragen")
    data = _read_json(path)
    servers = data.get("mcpServers")
    if not isinstance(servers, dict) or SERVER_NAME not in servers:
        return HostResult(host, True, "nicht eingetragen")
    del servers[SERVER_NAME]
    _write_json(path, data)
    return HostResult(host, True, f"entfernt aus {path}")


def json_status(path: Path, host: str) -> HostResult:
    try:
        entry = (_read_json(path).get("mcpServers") or {}).get(SERVER_NAME)
    except VocrError as exc:
        return HostResult(host, False, str(exc))
    if not isinstance(entry, dict):
        return HostResult(host, False, f"nicht eingetragen ({path})")
    return HostResult(host, True, f"eingetragen: {_shown(entry)}")


def _wanted_entry(env: HostEnv) -> dict:
    command, args = env.server_command()
    entry: dict = {"command": command, "args": args}
    if env.server_env():
        entry["env"] = env.server_env()
    return entry


# --------------------------------------------------------------------------- Claude Code


def _claude(env: HostEnv, *args: str) -> subprocess.CompletedProcess | None:
    exe = env.which("claude")
    if not exe:
        return None
    try:
        return env.run(
            [exe, *args], capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=CLAUDE_TIMEOUT, check=False, stdin=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return subprocess.CompletedProcess([exe, *args], 1, "", str(exc))


def _short(proc: subprocess.CompletedProcess) -> str:
    text = ((proc.stderr or "") + "\n" + (proc.stdout or "")).strip()
    return text.splitlines()[0][:200] if text else f"Exit {proc.returncode}"


def claude_code_install(env: HostEnv) -> HostResult:
    if env.project_mcp_json:
        return json_merge(env.project_mcp_json, _wanted_entry(env), "claude_code")
    command, args = env.server_command()
    proc = _claude(env, "mcp", "add", "--scope", "user", SERVER_NAME, "--", command, *args)
    if proc is None:
        return HostResult("claude_code", False, "`claude` nicht im PATH")
    output = f"{proc.stdout}\n{proc.stderr}".lower()
    if proc.returncode == 0:
        return HostResult("claude_code", True, "eingetragen (scope user)")
    if "already exists" in output:
        current = _claude(env, "mcp", "get", SERVER_NAME)
        text = f"{current.stdout}\n{current.stderr}" if current is not None else ""
        if command.replace("\\", "/").lower() in text.replace("\\", "/").lower():
            return HostResult("claude_code", True, "bereits eingetragen (scope user)")
        # Registered with a stale path (old install): replace it.
        _claude(env, "mcp", "remove", "--scope", "user", SERVER_NAME)
        again = _claude(env, "mcp", "add", "--scope", "user", SERVER_NAME, "--", command, *args)
        if again is not None and again.returncode == 0:
            return HostResult("claude_code", True, "veralteten Eintrag ersetzt (scope user)")
        return HostResult("claude_code", False, f"`claude mcp add` fehlgeschlagen: {_short(again) if again else 'claude fehlt'}")
    return HostResult("claude_code", False, f"`claude mcp add` fehlgeschlagen: {_short(proc)}")


def claude_code_remove(env: HostEnv) -> HostResult:
    if env.project_mcp_json:
        return json_remove(env.project_mcp_json, "claude_code")
    proc = _claude(env, "mcp", "remove", "--scope", "user", SERVER_NAME)
    if proc is None:
        return HostResult("claude_code", False, "`claude` nicht im PATH")
    output = f"{proc.stdout}\n{proc.stderr}".lower()
    if proc.returncode == 0:
        return HostResult("claude_code", True, "entfernt")
    if "no mcp server" in output or "not found" in output:
        return HostResult("claude_code", True, "nicht eingetragen")
    return HostResult("claude_code", False, f"`claude mcp remove` fehlgeschlagen: {_short(proc)}")


def claude_code_status(env: HostEnv) -> HostResult:
    if env.project_mcp_json:
        return json_status(env.project_mcp_json, "claude_code")
    proc = _claude(env, "mcp", "get", SERVER_NAME)
    if proc is None:
        return HostResult("claude_code", False, "`claude` nicht im PATH")
    if proc.returncode == 0:
        return HostResult("claude_code", True, "eingetragen")
    return HostResult("claude_code", False, "nicht eingetragen")


# --------------------------------------------------------------------------- Claude Desktop


def claude_desktop_install(env: HostEnv) -> HostResult:
    path = env.desktop_config
    if env.project:
        return HostResult("claude_desktop", False, "kein Projekt-Scope bei Claude Desktop (nur user)")
    if path is None or not path.parent.is_dir():
        return HostResult("claude_desktop", False, "Claude Desktop nicht gefunden")
    result = json_merge(path, _wanted_entry(env), "claude_desktop")
    if "bereits" not in result.message:
        result.message += " (Claude Desktop neu starten)"
    return result


def claude_desktop_remove(env: HostEnv) -> HostResult:
    return json_remove(env.desktop_config, "claude_desktop")


def claude_desktop_status(env: HostEnv) -> HostResult:
    path = env.desktop_config
    if path is None or not path.parent.is_dir():
        return HostResult("claude_desktop", False, "Claude Desktop nicht gefunden")
    return json_status(path, "claude_desktop")


# --------------------------------------------------------------------------- skills


def skill_targets(env: HostEnv, host: str) -> list[Path]:
    if host == "codex":
        return [env.codex_home / "skills" / SERVER_NAME / "SKILL.md"]
    if host == "claude_code":
        return [env.claude_home / "skills" / SERVER_NAME / "SKILL.md"]
    return []


def skill_install(env: HostEnv, host: str) -> list[HostResult]:
    results = []
    text = bundled_skill()
    for target in skill_targets(env, host):
        target.parent.mkdir(parents=True, exist_ok=True)
        if target.exists() and target.read_text(encoding="utf-8") == text:
            results.append(HostResult(host, True, f"Skill aktuell: {target}"))
            continue
        target.write_text(text, encoding="utf-8")
        results.append(HostResult(host, True, f"Skill kopiert: {target}"))
    return results


def skill_remove(env: HostEnv, host: str) -> list[HostResult]:
    results = []
    for target in skill_targets(env, host):
        if not target.exists():
            continue
        target.unlink()
        try:
            target.parent.rmdir()  # only if empty
        except OSError:
            pass
        results.append(HostResult(host, True, f"Skill entfernt: {target}"))
    return results


def skill_status(env: HostEnv, host: str) -> list[HostResult]:
    return [HostResult(host, t.exists(), f"Skill {'vorhanden' if t.exists() else 'fehlt'}: {t}") for t in skill_targets(env, host)]


# --------------------------------------------------------------------------- project AGENTS.md section

_SECTION_RE = re.compile(re.escape(AGENTS_START) + r".*?" + re.escape(AGENTS_END) + r"\r?\n?", re.S)


def agents_install(project: Path) -> HostResult:
    path = project / "AGENTS.md"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    match = _SECTION_RE.search(text)
    if match and match.group(0).replace("\r\n", "\n").rstrip("\n") == AGENTS_SECTION.rstrip("\n"):
        return HostResult("project", True, f"VOCR-Abschnitt aktuell: {path}")
    if match:
        new = text[: match.start()] + AGENTS_SECTION + text[match.end():]
    else:
        new = text + ("\n" if text and not text.endswith("\n") else "") + ("\n" if text.strip() else "") + AGENTS_SECTION
    _backup(path)
    path.write_text(new, encoding="utf-8")
    return HostResult("project", True, f"VOCR-Abschnitt {'aktualisiert' if match else 'geschrieben'}: {path}")


def agents_remove(project: Path) -> HostResult:
    path = project / "AGENTS.md"
    text = path.read_text(encoding="utf-8") if path.exists() else ""
    if not _SECTION_RE.search(text):
        return HostResult("project", True, "kein VOCR-Abschnitt in AGENTS.md")
    _backup(path)
    new = _SECTION_RE.sub("", text)
    new = re.sub(r"\n{3,}", "\n\n", new).rstrip("\n")
    path.write_text(new + "\n" if new else "", encoding="utf-8")
    return HostResult("project", True, f"VOCR-Abschnitt entfernt: {path}")


def agents_status(project: Path) -> HostResult:
    path = project / "AGENTS.md"
    present = path.exists() and bool(_SECTION_RE.search(path.read_text(encoding="utf-8")))
    return HostResult("project", present, f"VOCR-Abschnitt {'vorhanden' if present else 'fehlt'}: {path}")


# --------------------------------------------------------------------------- orchestration


def detected(env: HostEnv) -> dict[str, bool]:
    if env.project:
        return {"codex": True, "claude_code": True, "claude_desktop": False}  # project files are cheap
    return {
        "codex": env.codex_home.is_dir() or env.which("codex") is not None,
        "claude_code": env.which("claude") is not None,
        "claude_desktop": env.claude_desktop_dir is not None and env.claude_desktop_dir.is_dir(),
    }


def select_hosts(env: HostEnv, choices: dict[str, bool | None]) -> list[str]:
    """Explicit flags win; unset hosts are selected when detected."""
    found = detected(env)
    return [host for host in HOSTS if (choices.get(host) if choices.get(host) is not None else found[host])]


_INSTALL = {"codex": codex_install, "claude_code": claude_code_install, "claude_desktop": claude_desktop_install}
_REMOVE = {"codex": codex_remove, "claude_code": claude_code_remove, "claude_desktop": claude_desktop_remove}
_STATUS = {"codex": codex_status, "claude_code": claude_code_status, "claude_desktop": claude_desktop_status}


def _guarded(host: str, fn: Callable[[], HostResult | list[HostResult]]) -> list[HostResult]:
    try:
        result = fn()
    except (VocrError, OSError) as exc:
        return [HostResult(host, False, str(exc))]
    return result if isinstance(result, list) else [result]


def install(env: HostEnv, hosts: list[str]) -> list[HostResult]:
    results: list[HostResult] = []
    for host in hosts:
        results += _guarded(host, lambda h=host: _INSTALL[h](env))
        results += _guarded(host, lambda h=host: skill_install(env, h))
    if env.project and hosts:
        results += _guarded("project", lambda: agents_install(env.project))
    return results


def remove(env: HostEnv, hosts: list[str]) -> list[HostResult]:
    results: list[HostResult] = []
    for host in hosts:
        results += _guarded(host, lambda h=host: _REMOVE[h](env))
        results += _guarded(host, lambda h=host: skill_remove(env, h))
    if env.project and hosts:
        results += _guarded("project", lambda: agents_remove(env.project))
    return results


def status(env: HostEnv, hosts: list[str] | None = None) -> list[HostResult]:
    results: list[HostResult] = []
    for host in hosts or [h for h in HOSTS if not (env.project and h == "claude_desktop")]:
        results += _guarded(host, lambda h=host: _STATUS[h](env))
        results += _guarded(host, lambda h=host: skill_status(env, h))
    if env.project:
        results += _guarded("project", lambda: agents_status(env.project))
    return results


# --------------------------------------------------------------------------- self-update helpers

REPO_URL = "https://github.com/JeansBraindead/Codex-VOCR"


def registered_hosts(env: HostEnv) -> list[str]:
    """User-scope hosts where VOCR is currently registered (skill lines ignored)."""
    found = []
    for host in HOSTS:
        result = _guarded(host, lambda h=host: _STATUS[h](env))[0]
        if result.ok:
            found.append(host)
    return found


def host_flags(hosts_selected: list[str]) -> list[str]:
    names = {"codex": "codex", "claude_code": "claude-code", "claude_desktop": "claude-desktop"}
    return [f"--{names[h]}" if h in hosts_selected else f"--no-{names[h]}" for h in HOSTS]


def uv_tool_install(which: Callable[[str], str | None] = shutil.which, run=subprocess.run) -> str | None:
    """Path of `uv` if this running VOCR is a `uv tool install`, else None."""
    uv = which("uv")
    if not uv:
        return None
    try:
        tool_dir = run([uv, "tool", "dir"], capture_output=True, text=True, timeout=30, check=False).stdout.strip()
        listed = run([uv, "tool", "list"], capture_output=True, text=True, timeout=30, check=False).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    if not tool_dir or not re.search(r"^vocr\b", listed or "", re.M):
        return None
    try:
        Path(sys.prefix).resolve().relative_to(Path(tool_dir).resolve())
    except ValueError:
        return None  # a different VOCR (e.g. a dev venv) is running
    return uv


def update_commands(uv: str, vocr: str, hosts_selected: list[str], ref: str = "main") -> list[list[str]]:
    """upgrade, fallback reinstall, then refresh host registrations."""
    reinstall = [uv, "tool", "install", "--force", "--python", "3.12", f"git+{REPO_URL}@{ref}"]
    return [
        # `uv tool upgrade` keeps the originally installed ref, so a chosen ref reinstalls directly.
        [uv, "tool", "upgrade", "vocr"] if ref == "main" else reinstall,
        reinstall,
        [vocr, "hosts", "install", *host_flags(hosts_selected)] if hosts_selected else [],
    ]


def windows_update_script(commands: list[list[str]]) -> str:
    """A .cmd that runs after this process exited (Windows locks running exes)."""
    upgrade, fallback, refresh = (subprocess.list2cmdline(c) if c else "" for c in commands)
    lines = [
        "@echo off",
        "echo [VOCR] Update laeuft ...",
        "timeout /t 3 /nobreak >nul",
        f"{upgrade} || {fallback}",
        "if errorlevel 1 (echo [VOCR] Update fehlgeschlagen. Codex-App / Claude schliessen ^(sie halten vocr.exe offen^) und erneut versuchen. & pause & exit /b 1)",
    ]
    if refresh:
        lines.append(refresh)
    lines += ["echo [VOCR] Update fertig.", "pause"]
    return "\r\n".join(lines) + "\r\n"
