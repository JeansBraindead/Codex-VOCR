"""Pydantic data models shared by every VOCR module.

Everything durable goes through these models into `.vocr/ledger.jsonl`.
"""

from __future__ import annotations

import re

from datetime import datetime, timezone
from enum import Enum
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def short_id() -> str:
    return uuid4().hex[:8]


# --------------------------------------------------------------------------- intake

# The six topics the Visionary must have answered before planning.
# key -> (German label, question asked when missing)
INTAKE_TOPICS: dict[str, tuple[str, str]] = {
    "goal": ("Ziel", "Was soll am Ende konkret funktionieren und fuer wen?"),
    "scope": ("Arbeitsbereich", "Welche Dateien, Ordner oder Module darf VOCR anfassen?"),
    "acceptance": ("Akzeptanzkriterien", "Woran erkennst du eindeutig, dass die Aufgabe fertig ist?"),
    "verification": (
        "Verifikation",
        "Mit welchen Befehlen soll geprueft werden (z. B. `python -m pytest`)? 'keine' ist erlaubt.",
    ),
    "non_goals": ("Nicht-Ziele", "Was ist ausdruecklich NICHT Teil der Aufgabe?"),
    "bounds": (
        "Ausfuehrungsgrenzen",
        "Darf VOCR nur planen ('nur planen') oder Worker bis zum Review laufen lassen ('bis review')?",
    ),
}


class Intake(BaseModel):
    """User-stated facts. Never filled with assumptions."""

    goal: str = ""
    scope: str = ""
    acceptance: str = ""
    verification: str = ""
    non_goals: str = ""
    bounds: str = ""

    def missing(self) -> list[str]:
        return [key for key in INTAKE_TOPICS if not getattr(self, key).strip()]

    def merged(self, other: "Intake") -> "Intake":
        """Fill empty fields from `other`; never overwrite what the user already stated."""
        data = self.model_dump()
        for key, value in other.model_dump().items():
            if not data[key].strip() and value.strip():
                data[key] = value.strip()
        return Intake(**data)

    def run_allowed(self) -> bool:
        text = self.bounds.lower()
        words = set(re.findall(r"[a-zäöüß]+", text))
        if words & {"nicht", "kein", "keine", "keinen", "no", "not", "nur", "only", "never", "nie"} and not re.search(
            r"\bnur\s+(bis\s+)?(zum\s+)?review\b|\bbis\s+(zum\s+)?review\b", text
        ):
            return False  # any negation/limitation that is not "bis Review" stops before workers
        if re.search(r"\bnur\s+plan|\bplan\s+only|\bonly\s+plan", text):
            return False
        return bool(
            words & {"review", "run", "go", "worker", "ausfuehren", "ausführen", "umsetzen", "starten", "los", "ja"}
            or re.search(r"\b(ausf(ue|ü)hr|umsetz)", text)
        )


class Question(BaseModel):
    topic: str
    question: str


# --------------------------------------------------------------------------- planning


class Vision(BaseModel):
    id: str = Field(default_factory=lambda: f"V-{short_id()}")
    request: str
    intake: Intake
    created_at: datetime = Field(default_factory=utc_now)


class TaskStatus(str, Enum):
    planned = "planned"
    running = "running"
    accepted = "accepted"
    needs_changes = "needs_changes"
    blocked = "blocked"
    promoted = "promoted"
    aborted = "aborted"


OPEN_STATUSES = {TaskStatus.planned, TaskStatus.running, TaskStatus.accepted, TaskStatus.needs_changes, TaskStatus.blocked}


class Task(BaseModel):
    id: str
    vision_id: str
    title: str
    summary: str = ""
    scope: list[str]  # repo-relative globs, e.g. "src/app/**"
    acceptance: list[str] = Field(default_factory=list)
    checks: list[str] = Field(default_factory=list)  # shell commands run in the worktree
    non_goals: list[str] = Field(default_factory=list)
    depends_on: list[str] = Field(default_factory=list)
    context_query: str = ""
    status: TaskStatus = TaskStatus.planned
    attempts: int = 0
    branch: str | None = None
    worktree: str | None = None
    base_ref: str | None = None  # commit the worktree was created from
    base_branch: str | None = None  # branch promote merges into
    created_at: datetime = Field(default_factory=utc_now)
    updated_at: datetime = Field(default_factory=utc_now)


class TaskContract(BaseModel):
    """Authoritative worker handoff written to `.vocr/VOCR_TASK.json`."""

    schema_version: int = 2
    task_id: str
    title: str
    summary: str
    goal: str
    scope: list[str]
    acceptance: list[str]
    checks: list[str]
    non_goals: list[str]
    baseline: list["CheckResult"] = Field(default_factory=list)
    feedback: list[str] = Field(default_factory=list)  # issues from the previous attempt


# --------------------------------------------------------------------------- execution


class CheckResult(BaseModel):
    command: str
    status: str  # passed | failed | timeout | error
    exit_code: int | None = None
    output: str = ""


class Usage(BaseModel):
    input_tokens: int = 0
    cached_input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float | None = None
    estimated: bool = False

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


class BackendResult(BaseModel):
    backend: str
    exit_code: int
    text: str = ""  # final agent message
    log: str = ""  # full raw output (capped)
    usage: Usage = Field(default_factory=Usage)
    duration_seconds: float = 0.0
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out


# --------------------------------------------------------------------------- review


class WorkerStatus(str, Enum):
    done = "done"
    needs_info = "needs_info"
    blocked = "blocked"


class WorkerReport(BaseModel):
    """Structured end-of-turn report returned by a worker in its final message."""

    status: WorkerStatus = WorkerStatus.done
    summary: str = ""
    questions: list[str] = Field(default_factory=list)
    context_requests: list[str] = Field(default_factory=list)  # paths / symbols the worker needs in full
    notes: list[str] = Field(default_factory=list)


class Decision(str, Enum):
    accepted = "accepted"
    needs_changes = "needs_changes"
    blocked = "blocked"


class MemoryNoteKind(str, Enum):
    decision = "decision"
    convention = "convention"
    term = "term"
    check = "check"
    rejected_path = "rejected_path"


class MemoryNote(BaseModel):
    kind: MemoryNoteKind
    text: str
    refs: list[str] = Field(default_factory=list)

    @field_validator("text")
    @classmethod
    def compact(cls, value: str) -> str:
        text = value.strip()
        if not text:
            raise ValueError("memory note must not be empty")
        return text[:300]


class Finding(BaseModel):
    severity: str = "medium"  # low | medium | high
    path: str | None = None
    line: int | None = None
    body: str


class Review(BaseModel):
    task_id: str
    attempt: int
    decision: Decision
    summary: str
    gate_issues: list[str] = Field(default_factory=list)  # deterministic hard-gate failures
    findings: list[Finding] = Field(default_factory=list)  # AI reviewer findings
    checks: list[CheckResult] = Field(default_factory=list)
    changed_files: list[str] = Field(default_factory=list)
    reviewed_ref: str | None = None
    reviewer: str | None = None
    memory_notes: list[MemoryNote] = Field(default_factory=list)
    questions: list[str] = Field(default_factory=list)  # open questions raised by worker/review
    created_at: datetime = Field(default_factory=utc_now)


# --------------------------------------------------------------------------- ledger


class LedgerEvent(BaseModel):
    id: str = Field(default_factory=lambda: f"E-{short_id()}")
    type: str
    payload: dict
    created_at: datetime = Field(default_factory=utc_now)


TaskContract.model_rebuild()
