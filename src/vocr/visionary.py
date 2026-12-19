"""Visionary (clarify) and Organizer (plan).

Process rules:
- Planning starts only when all six intake topics are stated by the user.
- Missing information stays a question; nothing is assumed.
- Structured requests ("Ziel: ... Arbeitsbereich: ...") are parsed without
  any model call; a "Tasks:" section even skips the planner call.
- Model output is validated deterministically: scopes are clamped to the
  user's Arbeitsbereich, check commands not typed by the user are flagged.
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field

from vocr import context, guards
from vocr.backends import planner_backend, run_structured, worker_backend
from vocr.config import VocrError
from vocr.ctx import Ctx
from vocr.models import INTAKE_TOPICS, Intake, Question, Task, TaskStatus, Vision
from vocr.prompts import IntakeAnswer, PlanAnswer, PlannedTask, intake_prompt, plan_prompt

PLANNER_TIMEOUT = 900

SECTION_ALIASES: dict[str, list[str]] = {
    "goal": ["ziel", "zielbild", "goal"],
    "scope": ["arbeitsbereich", "scope", "bereich", "dateien"],
    "acceptance": ["akzeptanzkriterien", "akzeptanz", "done", "erfolg", "acceptance"],
    "verification": ["verifikation", "tests", "checks", "pruefung", "prüfung", "verification"],
    "non_goals": ["nicht-ziele", "nichtziele", "non-goals", "out-of-scope"],
    "bounds": ["ausfuehrung", "ausführung", "ausfuehrungsgrenzen", "ausführungsgrenzen", "ausfuhrungsgrenzen", "bounds"],
    "tasks": ["tasks", "aufgaben", "arbeitspakete"],
}
_SECTION_RE = re.compile(
    # Only at line start or after a sentence end, so prose like "die tests: sollen gruen sein"
    # is never mistaken for a section (and never becomes a shell check).
    r"(?im)(?:^[ \t]*|(?<=[.;!?] )|(?<=[.;!?]\t))("
    + "|".join(re.escape(alias) for aliases in SECTION_ALIASES.values() for alias in sorted(aliases, key=len, reverse=True))
    + r")\s*:"
)
NO_CHECKS = {"keine", "keiner", "none", "no", "nein", "-", "manuell", "manual"}


def parse_sections(text: str) -> dict[str, str]:
    alias_to_key = {alias: key for key, aliases in SECTION_ALIASES.items() for alias in aliases}
    matches = list(_SECTION_RE.finditer(text))
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        key = alias_to_key[match.group(1).lower()]
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        value = text[match.end() : end].strip(" \t\n.;")
        if value and key not in sections:
            sections[key] = value
    return sections


def parse_intake(text: str) -> Intake:
    sections = parse_sections(text)
    return Intake(**{key: sections.get(key, "") for key in INTAKE_TOPICS})


def split_items(text: str) -> list[str]:
    items: list[str] = []
    for chunk in re.split(r"[;\n]| / ", text):
        item = chunk.strip(" -*.,\t")
        if item:
            items.append(item)
    return items


def topic_questions(intake: Intake) -> list[Question]:
    return [Question(topic=key, question=INTAKE_TOPICS[key][1]) for key in intake.missing()]


# --------------------------------------------------------------------------- clarify


@dataclass
class Clarification:
    intake: Intake
    questions: list[Question] = field(default_factory=list)
    used_model: bool = False
    derived: list[str] = field(default_factory=list)  # topics the model filled, not the parser: need confirmation

    @property
    def ready(self) -> bool:
        return not self.intake.missing() and not self.questions


def clarify(ctx: Ctx, transcript: str, known: Intake | None = None, *, use_model: bool = True) -> Clarification:
    """Deterministic parse first; ask the model only if topics are still missing."""
    intake = (known or Intake()).merged(parse_intake(transcript))
    if not intake.missing():
        return Clarification(intake=intake)
    backend = planner_backend(ctx.settings)
    if not use_model or not backend.available():
        return Clarification(intake=intake, questions=topic_questions(intake))
    prompt = intake_prompt(transcript, intake, context.repo_overview(ctx.paths, limit=40))
    answer = run_structured(
        backend, prompt, IntakeAnswer, cwd=ctx.paths.root, timeout=PLANNER_TIMEOUT, on_result=ctx.record("vision")
    )
    proposed = answer.intake.model_copy(update={"bounds": ""})  # execution bounds only ever from the user
    merged = intake.merged(proposed)
    derived = [key for key in INTAKE_TOPICS if not getattr(intake, key).strip() and getattr(merged, key).strip()]
    intake = merged
    # Keep every model question: an ambiguity about an already-filled topic must stay a question.
    questions: list[Question] = []
    for question in answer.questions:
        if question.question.strip() and all(question.question != q.question for q in questions):
            questions.append(question)
    asked = {q.topic for q in questions}
    questions += [q for q in topic_questions(intake) if q.topic not in asked]
    return Clarification(intake=intake, questions=questions, used_model=bool(derived), derived=derived)


# --------------------------------------------------------------------------- plan


@dataclass
class Plan:
    tasks: list[Task]
    questions: list[Question] = field(default_factory=list)
    unconfirmed_checks: list[str] = field(default_factory=list)  # not literally typed by the user


def _static_dir(glob: str) -> str:
    positions = [pos for pos in (glob.find(c) for c in "*?[") if pos >= 0]
    if not positions:
        return glob
    prefix = glob[: min(positions)]
    return prefix.rsplit("/", 1)[0] if "/" in prefix else ""


def _covered(task_glob: str, user_globs: list[str]) -> bool:
    if task_glob in user_globs or "**" in user_globs:
        return True
    if not any(c in task_glob for c in "*?["):
        return guards.path_in_scope(task_glob, user_globs)
    root = _static_dir(task_glob)
    for user_glob in user_globs:
        if user_glob.endswith("/**"):
            base = user_glob[:-3]
            if root == base or root.startswith(base + "/"):
                return True
    return False


def _clamp_scope(task_scope: list[str], user_globs: list[str]) -> list[str]:
    globs = guards.normalize_scope(task_scope)
    if globs and all(_covered(g, user_globs) for g in globs):
        return globs
    return list(user_globs)


def _normalize_cmd(cmd: str) -> str:
    return " ".join(cmd.strip().strip("`").split()).lower()


def user_checks(intake: Intake) -> list[str]:
    if _normalize_cmd(intake.verification) in NO_CHECKS:
        return []
    return [item.strip("`") for item in split_items(intake.verification) if _normalize_cmd(item) not in NO_CHECKS]


def _new_task(ctx: Ctx, number: int, vision: Vision, **fields: object) -> Task:
    return Task(
        id=f"T{number}",
        vision_id=vision.id,
        non_goals=split_items(vision.intake.non_goals),
        **fields,  # type: ignore[arg-type]
    )


def plan_from_sections(ctx: Ctx, vision: Vision, tasks_text: str) -> Plan:
    """`Tasks: A @ src/a/** || B @ src/b/**; C` - `||` = parallel, `;`/newline = next group."""
    user_globs = guards.normalize_scope(split_items(vision.intake.scope))
    checks = user_checks(vision.intake)
    acceptance = split_items(vision.intake.acceptance)
    number = ctx.ledger.next_task_number()
    tasks: list[Task] = []
    previous: list[str] = []
    for group_text in re.split(r"[;\n]", tasks_text):
        group = [item.strip(" -*.,\t") for item in group_text.split("||") if item.strip(" -*.,\t")]
        current: list[str] = []
        for item in group:
            title, _, scope_text = item.partition(" @ ")
            scope = _clamp_scope([s for s in scope_text.split(",") if s.strip()], user_globs) if scope_text else list(user_globs)
            task = _new_task(
                ctx,
                number,
                vision,
                title=title.strip(),
                summary=f"{title.strip()} (Ziel: {vision.intake.goal})",
                scope=scope,
                acceptance=acceptance,
                checks=checks,
                depends_on=list(previous),
                context_query=context.infer_query(f"{title} {vision.intake.goal}"),
            )
            tasks.append(task)
            current.append(task.id)
            number += 1
        if current:
            previous = current
    return Plan(tasks=tasks)


def plan_with_model(ctx: Ctx, vision: Vision) -> Plan:
    query = context.infer_query(f"{vision.intake.goal} {vision.intake.scope}")
    pack = context.build_context_pack(
        ctx.paths, query, files=ctx.settings.context_files, span_tokens=ctx.settings.context_span_tokens
    )
    prompt = plan_prompt(vision.intake, vision.request, context.repo_overview(ctx.paths), pack)
    answer = run_structured(
        planner_backend(ctx.settings),
        prompt,
        PlanAnswer,
        cwd=ctx.paths.root,
        timeout=PLANNER_TIMEOUT,
        on_result=ctx.record("plan"),
    )
    if not answer.tasks:
        questions = answer.questions or [Question(topic="other", question="Der Planer konnte ohne Annahmen keinen Plan bilden. Bitte praezisiere den Auftrag.")]
        return Plan(tasks=[], questions=questions)

    return tasks_from_planned(ctx, vision, answer.tasks)


def tasks_from_planned(ctx: Ctx, vision: Vision, planned_tasks: list[PlannedTask]) -> Plan:
    """Validate model/host-authored tasks: clamp scopes, flag checks the user did not type."""
    user_globs = guards.normalize_scope(split_items(vision.intake.scope))
    typed = {_normalize_cmd(c) for c in user_checks(vision.intake)}
    number = ctx.ledger.next_task_number()
    tasks: list[Task] = []
    unconfirmed: list[str] = []
    for index, planned in enumerate(planned_tasks):
        checks = [c.strip().strip("`") for c in planned.checks if c.strip()]
        for check in checks:
            norm = _normalize_cmd(check)
            if norm not in typed and check not in unconfirmed:
                unconfirmed.append(check)
        deps = [f"T{number + d - 1}" for d in planned.depends_on if 1 <= d <= index]
        tasks.append(
            _new_task(
                ctx,
                number + index,
                vision,
                title=planned.title.strip()[:120] or f"Task {index + 1}",
                summary=planned.summary.strip(),
                scope=_clamp_scope(planned.scope, user_globs),
                acceptance=planned.acceptance or split_items(vision.intake.acceptance),
                checks=checks,
                depends_on=deps,
                context_query=context.infer_query(planned.context_query or f"{planned.title} {vision.intake.goal}"),
            )
        )
    return Plan(tasks=tasks, unconfirmed_checks=unconfirmed)


def make_plan(ctx: Ctx, vision: Vision, *, use_planner: bool = True) -> Plan:
    """`use_planner=False` (the request was structured, no model was needed to
    understand it) turns the intake into exactly one task without a model call."""
    if not guards.normalize_scope(split_items(vision.intake.scope)):
        return Plan(
            tasks=[],
            questions=[Question(topic="scope", question="Der Arbeitsbereich enthaelt keine gueltigen Pfade. Welche Dateien/Ordner genau (z. B. `src/app/`)?")],
        )
    tasks_text = parse_sections(vision.request).get("tasks", "")
    if tasks_text:
        plan = plan_from_sections(ctx, vision, tasks_text)
    elif not use_planner or not parse_intake(vision.request).missing():
        # Structured request without a Tasks section: one task, no planner call.
        plan = tasks_from_planned(ctx, vision, [default_task(vision)])
    else:
        plan = plan_with_model(ctx, vision)
    if plan.tasks:
        guards.plan_waves(plan.tasks, context.tracked_files(ctx.paths))
    return plan


def drop_checks(plan: Plan, commands: list[str]) -> None:
    for task in plan.tasks:
        task.checks = [c for c in task.checks if c not in commands]
    plan.unconfirmed_checks = []


def require_backend(ctx: Ctx) -> None:
    backend = worker_backend(ctx.settings)
    if not backend.available():
        raise VocrError(f"Backend '{backend.name}' ist nicht installiert. `vocr doctor` zeigt Details.")


def default_task(vision: Vision) -> PlannedTask:
    """One task straight from the intake (no model call)."""
    intake = vision.intake
    return PlannedTask(
        title=intake.goal[:80],
        summary=intake.goal,
        scope=split_items(intake.scope),
        acceptance=split_items(intake.acceptance),
        checks=user_checks(intake),
    )


_COMMIT_LOCK = threading.Lock()
_CLOSED = {TaskStatus.promoted, TaskStatus.aborted}


def commit_plan(ctx: Ctx, tasks: list[Task]) -> list[Task]:
    """Store planned tasks safely next to earlier visions.

    - IDs taken meanwhile (a second vision planned in parallel) are renumbered,
      dependencies follow.
    - A task overlapping an open task of an earlier vision waits for it to be
      promoted, so it starts from the merged base instead of conflicting later.
    """
    with _COMMIT_LOCK:
        existing = ctx.ledger.tasks()
        used = {t.id for t in existing}
        planned_numbers = [int(t.id[1:]) for t in tasks if t.id[1:].isdigit()]
        next_number = max([ctx.ledger.next_task_number(), *[n + 1 for n in planned_numbers]])
        rename: dict[str, str] = {}
        for task in tasks:
            if task.id in used:
                rename[task.id] = f"T{next_number}"
                next_number += 1
            used.add(rename.get(task.id, task.id))
        open_tasks = [t for t in existing if t.status not in _CLOSED]
        files = context.tracked_files(ctx.paths)
        stored: list[Task] = []
        for task in tasks:
            deps = [rename.get(d, d) for d in task.depends_on]
            for other in open_tasks:
                if other.id not in deps and guards.claims_overlap(task.scope, other.scope, files):
                    deps.append(other.id)
            task = task.model_copy(update={"id": rename.get(task.id, task.id), "depends_on": deps})
            ctx.ledger.add_task(task)
            stored.append(task)
        return stored
