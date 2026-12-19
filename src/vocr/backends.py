"""Adapter boundary to the model CLIs.

VOCR never talks to a model API directly. Every model call is one
non-interactive CLI run:

- codex (default): `codex exec` (ChatGPT login or API key, handled by Codex)
- claude (option): `claude -p --output-format json`

Two modes: "write" (worker, may edit files inside cwd) and "read"
(planner/reviewer, must not edit anything).
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Callable, Literal, Protocol, TypeVar

from pydantic import BaseModel, ValidationError

from vocr.config import Settings, VocrError
from vocr.models import BackendResult, Usage

Mode = Literal["write", "read"]
LineCallback = Callable[[str], None]
M = TypeVar("M", bound=BaseModel)

LOG_CAP = 200_000

# Set when the user interrupts a run: every running CLI tree is killed and no
# new model call starts. Cleared by RunLock when a new run begins.
STOP = threading.Event()
# While a run holds the lock, each worker/reviewer process records its PID here
# so a later `vocr run` can kill orphans of a hard-killed VOCR (taskkill /F, OOM).
PID_DIR: Path | None = None


class Backend(Protocol):
    name: str

    def available(self) -> bool: ...

    def run(
        self,
        prompt: str,
        *,
        cwd: Path,
        mode: Mode,
        timeout: int,
        on_line: LineCallback | None = None,
        schema: dict | None = None,
    ) -> BackendResult: ...


# --------------------------------------------------------------------------- process helper


def _image_name(pid: int) -> str:
    """Executable name of a live process, "" if gone. Guards against PID reuse."""
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["tasklist", "/FI", f"PID eq {pid}", "/FO", "CSV", "/NH"],
                capture_output=True, text=True, errors="replace", timeout=15, check=False,
            ).stdout.strip()
            if not out.startswith('"'):
                return ""
            return out.split('","')[0].strip('"').lower()
        out = subprocess.run(["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, errors="replace", timeout=15, check=False)
        return out.stdout.strip().lower()
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _record_pid(proc: subprocess.Popen) -> Path | None:
    if PID_DIR is None:
        return None
    try:
        PID_DIR.mkdir(parents=True, exist_ok=True)
        path = PID_DIR / f"{proc.pid}.json"
        path.write_text(json.dumps({"pid": proc.pid, "image": _image_name(proc.pid)}), encoding="utf-8")
        return path
    except OSError:
        return None


def kill_orphans(pid_dir: Path) -> int:
    """Kill CLI process trees left behind by a VOCR process that died hard."""
    killed = 0
    if not pid_dir.is_dir():
        return 0
    for path in pid_dir.glob("*.json"):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            pid, image = int(data["pid"]), str(data.get("image") or "")
        except (OSError, ValueError, KeyError, TypeError):
            path.unlink(missing_ok=True)
            continue
        if image and _image_name(pid) == image:
            _kill_pid_tree(pid)
            killed += 1
        path.unlink(missing_ok=True)
    return killed


def _kill_pid_tree(pid: int) -> None:
    if os.name == "nt":
        try:
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(pid)], capture_output=True, timeout=30, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass
    else:
        import signal

        try:
            os.killpg(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError, OSError):
            pass


def _kill_tree(proc: subprocess.Popen) -> None:
    if os.name == "nt":
        try:
            subprocess.run(
                ["taskkill", "/T", "/F", "/PID", str(proc.pid)],
                capture_output=True,
                timeout=30,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            proc.kill()
    else:
        import signal

        try:
            os.killpg(proc.pid, signal.SIGKILL)  # whole session: sh, node, pytest, ...
        except (ProcessLookupError, PermissionError):
            proc.kill()


def run_process(
    command: list[str] | str,
    *,
    cwd: Path,
    stdin_text: str,
    timeout: int,
    on_line: LineCallback | None = None,
) -> tuple[int, str, bool, float]:
    """Run a command, feed stdin on a thread (no pipe deadlock), stream stdout
    lines, kill the whole process tree on timeout.

    Returns (exit_code, output, timed_out, seconds).
    """
    started = time.monotonic()
    if STOP.is_set():
        return 130, "[vocr] Abgebrochen.", False, 0.0
    try:
        proc = subprocess.Popen(
            command,
            cwd=cwd,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            start_new_session=os.name != "nt",
        )
    except OSError as exc:
        name = command if isinstance(command, str) else command[0]
        return 127, f"Konnte {name} nicht starten: {exc}", False, 0.0

    def feed() -> None:
        try:
            assert proc.stdin is not None
            proc.stdin.write(stdin_text)
            proc.stdin.close()
        except (BrokenPipeError, OSError, ValueError):
            pass

    threading.Thread(target=feed, daemon=True).start()
    timed_out = threading.Event()

    def on_timeout() -> None:
        timed_out.set()
        _kill_tree(proc)

    lines: list[str] = []

    def read() -> None:
        size = 0
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                line = line.rstrip("\n")
                if size < LOG_CAP:
                    remaining = LOG_CAP - size
                    clipped = line if len(line) + 1 <= remaining else line[:remaining]
                    lines.append(clipped)
                    size += len(clipped) + 1
                if on_line:
                    try:
                        on_line(line)
                    except Exception:  # noqa: BLE001 - never stall stdout drain on callback error
                        pass
        except (OSError, ValueError):
            pass

    reader = threading.Thread(target=read, daemon=True)
    reader.start()
    pid_file = _record_pid(proc)
    stopped = False
    try:
        deadline = started + timeout
        while True:
            try:
                exit_code = proc.wait(timeout=max(0.05, min(1.0, deadline - time.monotonic())))
                break
            except subprocess.TimeoutExpired:
                if STOP.is_set():
                    stopped = True
                    _kill_tree(proc)
                    exit_code = 130
                    break
                if time.monotonic() >= deadline:
                    on_timeout()
                    try:
                        exit_code = proc.wait(timeout=30)
                    except subprocess.TimeoutExpired:
                        exit_code = 124
                    break
    except BaseException:
        # Ctrl-C / crash in VOCR: never leave a model CLI running on its own.
        STOP.set()
        _kill_tree(proc)
        raise
    finally:
        if pid_file is not None:
            pid_file.unlink(missing_ok=True)
    # Orphaned grandchildren may keep the pipe open; never hang on them.
    reader.join(timeout=10)
    if reader.is_alive() and proc.stdout is not None:
        try:
            proc.stdout.close()
        except OSError:
            pass
    if timed_out.is_set():
        lines.append(f"[vocr] Timeout nach {timeout}s, Prozess beendet.")
        exit_code = 124
    elif stopped:
        lines.append("[vocr] Abgebrochen.")
    return exit_code, "\n".join(lines), timed_out.is_set(), time.monotonic() - started


HANDOFF_FILES = ("VOCR_TASK.json", "CONTEXT_PACK.txt", "scope.json")
CLI_OVERHEAD_TOKENS = 7_000  # measured floor of an isolated agent-CLI request (system prompt + tools)


def estimate_usage(prompt: str, output: str, cwd: Path | None = None) -> Usage:
    """Fallback when the CLI reports no usage: prompt + handoff files the worker
    reads + the CLI's own fixed overhead. Marked as estimated."""
    chars = len(prompt)
    if cwd is not None:
        for name in HANDOFF_FILES:
            try:
                chars += (cwd / ".vocr" / name).stat().st_size
            except OSError:
                pass
    return Usage(input_tokens=chars // 4 + CLI_OVERHEAD_TOKENS, output_tokens=len(output) // 4, estimated=True)


# --------------------------------------------------------------------------- codex


_BUNDLED: list[str | None] = []


def bundled_codex() -> str | None:
    """The codex binary shipped inside the Codex desktop app, when no CLI is on
    PATH. Resolved per process: app updates move it to a new versioned folder."""
    if _BUNDLED:
        return _BUNDLED[0]
    found: str | None = None
    try:
        if os.name == "nt":
            out = subprocess.run(
                ["powershell", "-NoProfile", "-NonInteractive", "-Command", "(Get-AppxPackage -Name OpenAI.Codex).InstallLocation"],
                capture_output=True, text=True, errors="replace", timeout=20, check=False,
            ).stdout.strip().splitlines()
            for location in out:
                candidate = Path(location.strip()) / "app" / "resources" / "codex.exe"
                if location.strip() and candidate.is_file():
                    found = str(candidate)
                    break
        elif sys.platform == "darwin":
            for app in (Path("/Applications/Codex.app"), Path.home() / "Applications" / "Codex.app"):
                candidate = app / "Contents" / "Resources" / "codex"
                if candidate.is_file():
                    found = str(candidate)
                    break
    except (OSError, subprocess.TimeoutExpired):
        found = None
    _BUNDLED.append(found)
    return found


_HELP_CACHE: dict[str, str] = {}
_ASSUMED_HELP = "--color --json --output-last-message"  # all present in current `codex exec`


def _codex_help(executable: str) -> str:
    """Feature detection for older codex versions. A failed probe assumes the
    current flags (and is not cached) instead of silently dropping them."""
    if executable in _HELP_CACHE:
        return _HELP_CACHE[executable]
    try:
        result = subprocess.run(
            [executable, "exec", "--help"],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            stdin=subprocess.DEVNULL,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return _ASSUMED_HELP
    text = result.stdout + result.stderr
    if result.returncode != 0 or "--sandbox" not in text:
        return _ASSUMED_HELP
    _HELP_CACHE[executable] = text
    return text


_TOKENS_USED_RE = re.compile(r"tokens used:?\s*([\d.,]+)", re.IGNORECASE)


def parse_codex_output(raw: str) -> tuple[str, Usage | None]:
    """Extract final agent message and token usage from `codex exec --json` JSONL.

    Tolerates both the current event schema (item.completed / turn.completed)
    and older `msg`-wrapped events. Non-JSON lines are ignored.
    """
    final_text = ""
    usage: Usage | None = None
    for line in raw.splitlines():
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(event, dict):
            continue
        msg = event.get("msg") if isinstance(event.get("msg"), dict) else event
        kind = msg.get("type", "")
        item = msg.get("item") if isinstance(msg.get("item"), dict) else None
        if item and item.get("type") in {"agent_message", "assistant_message"}:
            final_text = item.get("text") or final_text
        elif kind == "agent_message" and isinstance(msg.get("message"), str):
            final_text = msg["message"]
        data = msg.get("usage") or (msg.get("info") or {}).get("total_token_usage")
        if isinstance(data, dict) and ("input_tokens" in data or "output_tokens" in data):
            usage = Usage(
                input_tokens=int(data.get("input_tokens") or 0),
                cached_input_tokens=int(data.get("cached_input_tokens") or 0),
                output_tokens=int(data.get("output_tokens") or 0),
            )
    if usage is None:
        match = _TOKENS_USED_RE.search(raw)
        if match:
            total = int(re.sub(r"[.,]", "", match.group(1)) or 0)
            usage = Usage(input_tokens=total, estimated=False)
    return final_text, usage


def _supports_config_flag(help_text: str) -> bool:
    return bool(re.search(r"(?<!\w)(?:-c|--config)(?!\w)", help_text))


class CodexBackend:
    name = "codex"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.executable = shutil.which(settings.codex_command or "codex") or (
            None if settings.codex_command else bundled_codex()
        )
        self.model_override: str | None = None
        self.effort_override: str | None = None

    def available(self) -> bool:
        return self.executable is not None

    def build_command(self, cwd: Path, mode: Mode, last_message: Path) -> list[str]:
        assert self.executable
        help_text = _codex_help(self.executable)
        command = [self.executable, "exec"]
        if mode == "write" and self.settings.sandbox == "danger-full-access":
            command.append("--dangerously-bypass-approvals-and-sandbox")
        else:
            command += ["--sandbox", "workspace-write" if mode == "write" else "read-only"]
        command += ["--cd", str(cwd), "--skip-git-repo-check"]
        if _supports_config_flag(help_text):
            # Disable MCP servers selectively (no --ignore-user-config) to avoid
            # loading VOCR's own MCP server and keep user auth/config intact.
            command += ["-c", "mcp_servers={}"]
            # Spawned roles are sealed off from the user's Codex: no memories in
            # or out, no web, no approval prompts (exec would reject them; the
            # sandbox still applies).
            command += [
                "-c", "memories.use_memories=false",
                "-c", "memories.generate_memories=false",
                "-c", 'web_search="disabled"',
                "-c", 'approval_policy="never"',
            ]
            if self.effort_override:
                command += ["-c", f"model_reasoning_effort={self.effort_override}"]
        if "--ephemeral" in help_text:
            command.append("--ephemeral")  # no session files in ~/.codex, nothing in the app's history
        if "--color" in help_text:
            command += ["--color", "never"]
        if "--json" in help_text:
            command.append("--json")
        if "--output-last-message" in help_text:
            command += ["--output-last-message", str(last_message)]
        model = self.model_override or self.settings.codex_model
        if model:
            command += ["--model", model]
        command.append("-")  # prompt from stdin
        return command

    supports_schema = True

    def run(
        self, prompt: str, *, cwd: Path, mode: Mode, timeout: int, on_line: LineCallback | None = None, schema: dict | None = None
    ) -> BackendResult:
        if not self.available():
            raise VocrError("Codex CLI nicht gefunden. Installiere sie mit `npm i -g @openai/codex` und logge dich mit `codex login` ein.")
        with tempfile.TemporaryDirectory(prefix="vocr-codex-") as tmp:
            last_message = Path(tmp) / "last_message.txt"
            command = self.build_command(cwd, mode, last_message)
            if schema is not None and "--output-schema" in _codex_help(self.executable or ""):
                schema_file = Path(tmp) / "schema.json"
                schema_file.write_text(json.dumps(strict_schema(schema)), encoding="utf-8")
                command[-1:-1] = ["--output-schema", str(schema_file)]  # before the trailing "-"
            exit_code, log, timed_out, seconds = run_process(
                command, cwd=cwd, stdin_text=prompt, timeout=timeout, on_line=on_line
            )
            text, usage = parse_codex_output(log)
            if last_message.exists():
                text = last_message.read_text(encoding="utf-8", errors="replace").strip() or text
        # Never fall back to the raw log as "the answer": it echoes the prompt,
        # which contains untrusted diff text (prompt-injection route).
        return BackendResult(
            backend=self.name,
            exit_code=exit_code,
            text=text,
            log=log,
            usage=usage or estimate_usage(prompt, log, cwd),
            duration_seconds=seconds,
            timed_out=timed_out,
        )


# --------------------------------------------------------------------------- claude


class ClaudeBackend:
    name = "claude"
    READ_TOOLS = "Read,Glob,Grep"
    WRITE_TOOLS = "Read,Glob,Grep,Edit,Write,MultiEdit"

    def __init__(self, settings: Settings) -> None:
        self.settings = settings
        self.executable = shutil.which(settings.claude_command or "claude")
        self.model_override: str | None = None
        self.effort_override: str | None = None

    def available(self) -> bool:
        return self.executable is not None

    def build_command(self, mode: Mode) -> list[str]:
        assert self.executable
        command = [
            self.executable,
            "-p",
            "--output-format",
            "stream-json",  # events incl. tool calls (files read); final "result" line as before
            "--verbose",
            # Isolate from user/project MCP servers (prevents VOCR MCP recursion
            # and avoids sending unused MCP schemas on every turn).
            "--strict-mcp-config",
            "--no-session-persistence",
        ]
        if not self.settings.load_project_docs:
            command += ["--setting-sources", ""]
        if mode == "write":
            tools = self.WRITE_TOOLS + (",Bash" if self.settings.claude_allow_bash else "")
            command += ["--permission-mode", "acceptEdits", "--tools", tools, "--allowedTools", tools]
            if not self.settings.claude_allow_bash:
                command += ["--disallowedTools", "Bash"]
        else:
            command += [
                "--tools",
                self.READ_TOOLS,
                "--allowedTools",
                self.READ_TOOLS,
                "--disallowedTools",
                "Edit,Write,MultiEdit,Bash,NotebookEdit",
            ]
        model = self.model_override or self.settings.claude_model
        if model:
            command += ["--model", model]
        if self.effort_override:
            command += ["--effort", self.effort_override]
        return command

    supports_schema = True

    def run(
        self, prompt: str, *, cwd: Path, mode: Mode, timeout: int, on_line: LineCallback | None = None, schema: dict | None = None
    ) -> BackendResult:
        if not self.available():
            raise VocrError("Claude Code CLI nicht gefunden. Installiere sie mit `npm i -g @anthropic-ai/claude-code`.")
        command = self.build_command(mode)
        if schema is not None and "--json-schema" in _claude_help(self.executable):
            command += ["--json-schema", json.dumps(strict_schema(schema), separators=(",", ":"))]
        exit_code, log, timed_out, seconds = run_process(
            command, cwd=cwd, stdin_text=prompt, timeout=timeout, on_line=on_line
        )
        text, usage, is_error = parse_claude_output(log)
        if is_error and exit_code == 0:
            exit_code = 1
        return BackendResult(
            backend=self.name,
            exit_code=exit_code,
            text=text,
            log=log,
            usage=usage or estimate_usage(prompt, log, cwd),
            duration_seconds=seconds,
            timed_out=timed_out,
        )


def parse_claude_output(raw: str) -> tuple[str, Usage | None, bool]:
    data: dict | None = None
    # Prefer a standalone JSON result line from the tail so stray log lines
    # containing braces before/after the JSON output cannot break parsing.
    for line in reversed(raw.splitlines()):
        stripped = line.strip()
        if not (stripped.startswith("{") and stripped.endswith("}")):
            continue
        try:
            candidate = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if isinstance(candidate, dict) and (
            candidate.get("type") == "result" or "result" in candidate or "usage" in candidate
        ):
            data = candidate
            break
    if data is None:
        start = raw.find("{")
        end = raw.rfind("}")
        if start < 0 or end <= start:
            return raw.strip(), None, False
        try:
            candidate = json.loads(raw[start : end + 1])
        except json.JSONDecodeError:
            return raw.strip(), None, False
        if not isinstance(candidate, dict):
            return raw.strip(), None, False
        data = candidate
    usage_data = data.get("usage") or {}
    usage = Usage(
        input_tokens=int(usage_data.get("input_tokens") or 0)
        + int(usage_data.get("cache_read_input_tokens") or 0)
        + int(usage_data.get("cache_creation_input_tokens") or 0),
        cached_input_tokens=int(usage_data.get("cache_read_input_tokens") or 0),
        output_tokens=int(usage_data.get("output_tokens") or 0),
        cost_usd=data.get("total_cost_usd"),
    )
    structured = data.get("structured_output")
    text = json.dumps(structured, ensure_ascii=False) if isinstance(structured, dict) else str(data.get("result") or "")
    return text, usage, bool(data.get("is_error"))


# --------------------------------------------------------------------------- selection

BACKENDS: dict[str, Callable[[Settings], Backend]] = {"codex": CodexBackend, "claude": ClaudeBackend}


def get_backend(name: str, settings: Settings) -> Backend:
    try:
        return BACKENDS[name](settings)
    except KeyError as exc:
        raise VocrError(f"Unbekanntes Backend '{name}'.") from exc


Role = Literal["planner", "worker", "reviewer"]

# cost_mode -> role -> backend -> (model, effort). "" = leave the CLI default.
# The reviewer is a safety gate and never drops below medium effort.
_TIERS: dict[str, dict[str, dict[str, tuple[str, str]]]] = {
    "sparsam": {
        "planner": {"claude": ("haiku", "low"), "codex": ("", "low")},
        "worker": {"claude": ("sonnet", "medium"), "codex": ("", "medium")},
        "reviewer": {"claude": ("sonnet", "medium"), "codex": ("", "medium")},
    },
    "default": {},
    "max": {
        "planner": {"claude": ("@best", "high"), "codex": ("", "high")},
        "worker": {"claude": ("@best", "max"), "codex": ("", "xhigh")},
        "reviewer": {"claude": ("@best", "max"), "codex": ("", "xhigh")},
    },
}
_ESCALATE = {"sparsam": "default", "default": "max", "max": "max"}
_CLAUDE_HELP: dict[str, str] = {}


def _claude_help(executable: str | None) -> str:
    if not executable:
        return ""
    if executable not in _CLAUDE_HELP:
        try:
            out = subprocess.run([executable, "--help"], capture_output=True, text=True, errors="replace", timeout=30, check=False)
            _CLAUDE_HELP[executable] = out.stdout + out.stderr
        except (OSError, subprocess.TimeoutExpired):
            return ""
    return _CLAUDE_HELP[executable]


def tier_choice(settings: Settings, role: Role, backend_name: str, *, escalate: bool = False, executable: str | None = None) -> tuple[str, str]:
    """(model, effort) the orchestrator picks for a role; explicit settings win."""
    mode = _ESCALATE[settings.cost_mode] if escalate else settings.cost_mode
    model, effort = _TIERS.get(mode, {}).get(role, {}).get(backend_name, ("", ""))
    if model == "@best":
        help_text = _claude_help(executable)
        model = "fable" if "fable" in help_text else "opus"
    if effort in {"xhigh", "max"} and backend_name == "claude" and effort not in _claude_help(executable):
        effort = "high"  # older Claude Code without the level
    explicit_model = getattr(settings, f"{role}_model", "")
    explicit_effort = getattr(settings, f"{role}_effort", "")
    backend_model = settings.codex_model if backend_name == "codex" else settings.claude_model
    return (explicit_model or backend_model or model, explicit_effort or effort)


def _apply_role(backend: Backend, *, model: str = "", effort: str = "") -> Backend:
    if model.strip() and hasattr(backend, "model_override"):
        backend.model_override = model.strip()  # type: ignore[attr-defined]
    if effort.strip() and hasattr(backend, "effort_override"):
        backend.effort_override = effort.strip()  # type: ignore[attr-defined]
    return backend


def _for_role(backend: Backend, settings: Settings, role: Role, escalate: bool = False) -> Backend:
    model, effort = tier_choice(settings, role, backend.name, escalate=escalate, executable=getattr(backend, "executable", None))
    return _apply_role(backend, model=model, effort=effort)


def worker_backend(settings: Settings, *, escalate: bool = False) -> Backend:
    """escalate=True (retry after needs_changes): one cost tier up."""
    return _for_role(get_backend(settings.provider, settings), settings, "worker", escalate)


def planner_backend(settings: Settings) -> Backend:
    """Planner / question-resolver backend (worker provider, planner tier)."""
    return _for_role(get_backend(settings.provider, settings), settings, "planner")


def reviewer_backend(settings: Settings) -> Backend:
    """`auto` picks the other provider when it is installed (independent
    second opinion), else falls back to the worker provider."""
    if settings.reviewer != "auto":
        backend = get_backend(settings.reviewer, settings)
    else:
        other = "claude" if settings.provider == "codex" else "codex"
        candidate = get_backend(other, settings) if other in BACKENDS else None
        backend = candidate if candidate is not None and candidate.available() else worker_backend(settings)
    return _for_role(backend, settings, "reviewer")


# --------------------------------------------------------------------------- structured output


def extract_json_object(text: str) -> str:
    text = text.strip()
    fence = re.search(r"```(?:json)?\s*(\{.*\})\s*```", text, re.DOTALL)
    if fence:
        return fence.group(1)
    start = text.find("{")
    end = text.rfind("}")
    if start >= 0 and end > start:
        return text[start : end + 1]
    return text


def strict_schema(schema: dict) -> dict:
    """Pydantic JSON schema -> strict structured-output schema: every object
    closed (additionalProperties false) with all properties required; no
    defaults/titles. Values the model may omit are nullable or have defaults
    on the Pydantic side, which still validates the answer."""

    def walk(node: object) -> object:
        if isinstance(node, dict):
            out = {k: walk(v) for k, v in node.items() if k not in {"default", "title"}}
            if out.get("type") == "object" and isinstance(out.get("properties"), dict):
                out["additionalProperties"] = False
                out["required"] = list(out["properties"])
            return out
        if isinstance(node, list):
            return [walk(item) for item in node]
        return node

    return walk(schema)  # type: ignore[return-value]


def run_structured(
    backend: Backend,
    prompt: str,
    model: type[M],
    *,
    cwd: Path,
    timeout: int,
    on_result: Callable[[BackendResult], None] | None = None,
) -> M:
    """Read-only call that must answer with one JSON object matching `model`.
    One corrective retry; then a VocrError (never a guessed result)."""
    attempt_prompt = prompt
    last_error = ""
    # The CLI enforces the schema where it can (codex --output-schema, claude
    # --json-schema); Pydantic stays the gate. A CLI that rejects the schema
    # gets the same call once more without it.
    schema = model.model_json_schema() if getattr(backend, "supports_schema", False) else None
    for attempt in range(2):
        if schema is not None:
            result = backend.run(attempt_prompt, cwd=cwd, mode="read", timeout=timeout, schema=schema)
            if not result.ok and not result.timed_out and not STOP.is_set():
                if on_result:
                    on_result(result)
                schema = None
                result = backend.run(attempt_prompt, cwd=cwd, mode="read", timeout=timeout)
        else:
            result = backend.run(attempt_prompt, cwd=cwd, mode="read", timeout=timeout)
        if on_result:
            on_result(result)
        if not result.ok:
            tail = result.log[-800:].strip()
            raise VocrError(f"{backend.name} ist fehlgeschlagen (exit {result.exit_code}).\n{tail}")
        try:
            return model.model_validate_json(extract_json_object(result.text))
        except ValidationError as exc:
            last_error = str(exc)[:1500]
            attempt_prompt = (
                f"{prompt}\n\n# KORREKTUR\nDeine letzte Antwort war kein gueltiges JSON fuer das Schema.\n"
                f"Fehler:\n{last_error}\nAntworte jetzt NUR mit dem JSON-Objekt, ohne Markdown."
            )
    raise VocrError(f"{backend.name} lieferte kein gueltiges JSON ({model.__name__}): {last_error}")
