"""Repo location and settings.

Settings live in `.vocr/config.json` (written by `vocr init`) and can be
overridden per shell with `VOCR_<KEY>` environment variables.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field, ValidationError


class VocrError(RuntimeError):
    """User-facing error: printed without traceback by the CLI."""


class Settings(BaseModel):
    provider: Literal["codex", "claude"] = "codex"  # planner + worker
    reviewer: Literal["auto", "codex", "claude"] = "auto"  # auto = other provider if installed
    workers: int = Field(default=0, ge=0, le=8)  # 0 = auto (min(ready tasks, 3))
    max_retries: int = Field(default=2, ge=0, le=5)
    timeout: int = Field(default=3600, ge=60)  # seconds per worker run
    check_timeout: int = Field(default=600, ge=10)
    sandbox: Literal["workspace-write", "danger-full-access"] = "workspace-write"
    approve_all: bool = False  # skip VOCR-internal confirmations; promote stays review-gated
    baseline_checks: bool = True
    project_memory: bool = True
    context_files: int = Field(default=12, ge=1, le=50)
    context_span_tokens: int = Field(default=900, ge=0)
    codex_command: str = ""  # explicit path to the codex binary (default: PATH lookup)
    claude_command: str = ""
    # Cost tier, the orchestrator picks model + reasoning effort per role:
    # sparsam = cheap planner, mid worker/reviewer, escalates on retry;
    # default = backend defaults; max = strongest model, highest effort everywhere.
    # Explicit *_model / *_effort settings always win over the tier.
    cost_mode: Literal["sparsam", "default", "max"] = "default"
    prompt_mode: Literal["inline", "files"] = "inline"
    # strict: the worker runs in a separate stub workspace (target files full,
    # dependencies as signature skeletons, more on request); normal: full worktree.
    isolation: Literal["normal", "strict"] = "normal"
    isolation_expand_rounds: int = Field(default=3, ge=0, le=6)  # inline = contract + graph slice appended after the cached prefix
    planner_model: str = ""  # empty = chosen by cost_mode; also used by the question resolver
    worker_model: str = ""
    reviewer_model: str = ""
    planner_effort: str = ""  # "", low, medium, high, xhigh, max (codex reasoning effort / claude --effort)
    worker_effort: str = ""
    reviewer_effort: str = ""
    token_budget_factor: float = Field(default=4.0, ge=0)  # stop retries above factor x median worker tokens; 0 = off
    session_cap_mb: float = Field(default=20.0, gt=0)  # distill + delete .vocr/sessions above this size
    load_project_docs: bool = True  # let workers read the repo's AGENTS.md/CLAUDE.md conventions
    codex_model: str = ""
    claude_model: str = ""
    claude_allow_bash: bool = False


SETTING_KEYS = list(Settings.model_fields)


class Paths:
    def __init__(self, root: Path) -> None:
        self.root = root.resolve()
        self.home = self.root / ".vocr"
        self.config = self.home / "config.json"
        self.ledger = self.home / "ledger.jsonl"
        self.graph = self.home / "graph.json"
        self.memory = self.home / "memory.jsonl"
        self.run_pid = self.home / "run.pid"
        self.run_log = self.home / "run.log"
        self.worktrees = self.root.parent / f"{self.root.name}.vocr-worktrees"


def find_repo_root(start: Path | None = None) -> Path:
    cwd = (start or Path.cwd()).resolve()
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--show-toplevel"],
            cwd=cwd,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            stdin=subprocess.DEVNULL,
            check=False,
        )
    except OSError as exc:
        raise VocrError("Git ist nicht installiert oder nicht im PATH.") from exc
    if result.returncode != 0:
        raise VocrError(f"{cwd} ist kein Git-Repository. Fuehre zuerst `git init` aus.")
    return Path(result.stdout.strip()).resolve()


def _coerce(raw: str, key: str) -> object:
    annotation = Settings.model_fields[key].annotation
    if annotation is bool:
        return raw.strip().lower() in {"1", "true", "yes", "on", "ja"}
    if annotation is int:
        return int(raw)
    if annotation is float:
        return float(raw)
    return raw.strip()


def load_settings(paths: Paths) -> Settings:
    data: dict = {}
    if paths.config.exists():
        try:
            data = json.loads(paths.config.read_text(encoding="utf-8-sig"))
        except json.JSONDecodeError as exc:
            raise VocrError(f"{paths.config} ist kein gueltiges JSON: {exc}") from exc
    data = {key: value for key, value in data.items() if key in SETTING_KEYS}
    for key in SETTING_KEYS:
        env_value = os.getenv(f"VOCR_{key.upper()}")
        if env_value is not None and env_value != "":
            try:
                data[key] = _coerce(env_value, key)
            except ValueError as exc:
                raise VocrError(f"VOCR_{key.upper()}={env_value!r} ist ungueltig.") from exc
    try:
        return Settings(**data)
    except ValidationError as exc:
        raise VocrError(f"Ungueltige VOCR-Konfiguration: {exc}") from exc


def save_setting(paths: Paths, key: str, raw_value: str) -> Settings:
    if key not in SETTING_KEYS:
        raise VocrError(f"Unbekannter Schluessel '{key}'. Erlaubt: {', '.join(SETTING_KEYS)}")
    data: dict = {}
    if paths.config.exists():
        data = json.loads(paths.config.read_text(encoding="utf-8"))
    try:
        data[key] = _coerce(raw_value, key)
    except ValueError as exc:
        raise VocrError(f"Ungueltiger Wert fuer {key}: {raw_value!r}") from exc
    try:
        settings = Settings(**{k: v for k, v in data.items() if k in SETTING_KEYS})
    except ValidationError as exc:
        raise VocrError(f"Ungueltiger Wert fuer {key}: {exc.errors()[0]['msg']}") from exc
    write_settings(paths, settings)
    return settings


def write_settings(paths: Paths, settings: Settings) -> None:
    paths.home.mkdir(parents=True, exist_ok=True)
    paths.config.write_text(settings.model_dump_json(indent=2) + "\n", encoding="utf-8")
