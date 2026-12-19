"""Code + Review: worktree -> worker -> commit -> gates -> AI review -> retry.

Hard gates (deterministic, cannot be talked around by a model):
  worker exit code, non-empty diff, scope, secrets, checks.
The AI review only runs when all hard gates are clean, and a task is
`accepted` only if both agree. Promote additionally requires that the
branch head is exactly the reviewed commit and that you confirm.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import shutil
import threading
import tempfile
import time
from pathlib import Path

from vocr import backends, context, gitops, guards, sessions, ui
from vocr.backends import (
    extract_json_object,
    planner_backend,
    reviewer_backend,
    run_process,
    run_structured,
    worker_backend,
)
from vocr.config import VocrError
from vocr.ctx import Ctx
from vocr.memory import ProjectMemory
from vocr.models import (
    BackendResult,
    CheckResult,
    Decision,
    Review,
    Task,
    TaskContract,
    TaskStatus,
    WorkerReport,
    WorkerStatus,
    short_id,
)
from vocr.prompts import (
    QuestionResolveAnswer,
    ReviewAnswer,
    resolve_questions_prompt,
    review_prompt,
    task_markdown,
    worker_prompt,
)

DIFF_CAP = 60_000
REVIEW_TIMEOUT = 1200
RESOLVE_TIMEOUT = 300
MAX_QUESTION_RESOLVE_ROUNDS = 1
WARMUP_STAGGER = 8.0  # first worker's request reaches the API first, siblings hit its prompt cache
_WORKER_RESULT_RE = re.compile(r"VOCR_RESULT\s*:?\s*", re.IGNORECASE)


# --------------------------------------------------------------------------- helpers


def distill(text: str, max_chars: int = 1500) -> str:
    """Keep the informative tail of failing output: last traceback, else the
    first error window, else the tail."""
    marker = "Traceback (most recent call last):"
    index = text.rfind(marker)
    if index >= 0:
        block = text[index:].splitlines()
        keep = [block[0]] + [
            line
            for line in block[1:]
            if "site-packages" not in line.replace("\\", "/") and "/lib/python" not in line.replace("\\", "/").lower()
        ]
        return "\n".join(keep)[-max_chars:]
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if re.search(r"error|failed|exception|assert", line, re.IGNORECASE):
            return "\n".join(lines[max(0, i - 2) : i + 12])[-max_chars:]
    return text[-max_chars:]


def run_checks(commands: list[str], cwd: Path, timeout: int) -> list[CheckResult]:
    results: list[CheckResult] = []
    for command in commands:
        # Windows: pass one command line so cmd.exe sees the user's quoting verbatim.
        shell: list[str] | str = f'cmd /d /s /c "{command}"' if os.name == "nt" else ["sh", "-c", command]
        code, output, timed_out, _ = run_process(shell, cwd=cwd, stdin_text="", timeout=timeout)
        status = "timeout" if timed_out else ("passed" if code == 0 else "failed")
        results.append(CheckResult(command=command, status=status, exit_code=code, output=output[-4000:]))
    return results


def checks_text(results: list[CheckResult]) -> str:
    if not results:
        return "(keine Checks definiert)"
    parts = []
    for result in results:
        parts.append(f"- `{result.command}`: {result.status}")
        if result.status != "passed":
            parts.append(distill(result.output, 800))
    return "\n".join(parts)


def contract_for(ctx: Ctx, task: Task, *, baseline: list[CheckResult], feedback: list[str]) -> TaskContract:
    vision = ctx.ledger.vision(task.vision_id)
    return TaskContract(
        task_id=task.id,
        title=task.title,
        summary=task.summary or task.title,
        goal=vision.intake.goal if vision else task.title,
        scope=task.scope,
        acceptance=task.acceptance,
        checks=task.checks,
        non_goals=task.non_goals,
        baseline=[CheckResult(command=b.command, status=b.status, output=distill(b.output, 400)) for b in baseline],
        feedback=feedback,
    )


def parse_worker_report(text: str) -> WorkerReport | None:
    """Parse an optional structured VOCR_RESULT block from a worker's final message."""
    if not text or not text.strip():
        return None
    matches = list(_WORKER_RESULT_RE.finditer(text))
    candidates = [text[matches[-1].end() :]] if matches else [text]
    for candidate in candidates:
        raw = extract_json_object(candidate)
        if not raw.lstrip().startswith("{"):
            continue
        try:
            data = json.loads(raw)
        except json.JSONDecodeError:
            continue
        if not isinstance(data, dict):
            continue
        if not matches and data.get("status") not in {s.value for s in WorkerStatus}:
            continue
        try:
            return WorkerReport.model_validate(data)
        except ValueError:
            continue
    return None


def scope_policy_for(task: Task) -> dict:
    return {
        "task_id": task.id,
        "allowed_globs": task.scope,
        "denied": [".git/**", ".vocr/**", ".env", "secrets"],
        "note": "Changed files outside allowed_globs fail the VOCR scope gate.",
    }


def write_handoff(ctx: Ctx, task: Task, contract: TaskContract, focus: list[str] | None = None) -> tuple[dict, str]:
    """Contract, scope policy and untrusted context are physically separate files.
    Returns (scope_policy, graph_slice) for optional inline prompting.

    focus (retry): only the files named in findings / already changed. Reviewed
    work is settled, so the worker gets just enough context to fix the rest."""
    assert task.worktree
    handoff = Path(task.worktree) / ".vocr"
    handoff.mkdir(parents=True, exist_ok=True)
    (handoff / "VOCR_TASK.json").write_text(contract.model_dump_json(indent=2), encoding="utf-8")
    (handoff / "VOCR_TASK.md").write_text(task_markdown(task, contract.goal), encoding="utf-8")
    scope = scope_policy_for(task)
    (handoff / "scope.json").write_text(json.dumps(scope, indent=2), encoding="utf-8")
    query = task.context_query or context.infer_query(task.title)
    memory_brief, boosts = "", None
    if focus:
        focus_query = context.infer_query(" ".join(focus))
        files = min(4, ctx.settings.context_files)
        pack = context.build_context_pack(ctx.paths, focus_query, files=files, span_tokens=min(450, ctx.settings.context_span_tokens))
        (handoff / "CONTEXT_PACK.txt").write_text(pack, encoding="utf-8")
        graph_slice = context.build_graph_slice(ctx.paths, focus_query, scope=focus, files=files, span_tokens=min(300, ctx.settings.context_span_tokens))
        return scope, graph_slice
    if ctx.settings.project_memory:
        memory = ProjectMemory(ctx.paths.memory)
        memory_brief = memory.brief(query)
        boosts = memory.file_boosts(query)
    pack = context.build_context_pack(
        ctx.paths,
        query,
        files=ctx.settings.context_files,
        span_tokens=ctx.settings.context_span_tokens,
        boosts=boosts,
        extra=memory_brief,
    )
    (handoff / "CONTEXT_PACK.txt").write_text(pack, encoding="utf-8")
    graph_slice = context.build_graph_slice(
        ctx.paths,
        query,
        scope=task.scope,
        files=min(8, ctx.settings.context_files),
        span_tokens=min(450, ctx.settings.context_span_tokens),
        boosts=boosts,
        extra=memory_brief,
    )
    return scope, graph_slice


def resolve_worker_questions(
    ctx: Ctx,
    task: Task,
    contract: TaskContract,
    report: WorkerReport,
    graph_slice: str,
    worktree: Path,
) -> tuple[list[str], list[str]]:
    """Cross-check worker questions read-only against the repo and contract.

    Returns (resolved_feedback_lines, remaining_questions). Questions without
    concrete evidence or requiring user judgment always stay in remaining_questions.
    """
    questions = [q.strip() for q in report.questions if q.strip()]
    if not questions:
        return [], []
    backend = planner_backend(ctx.settings)
    if not backend.available():
        return [], questions
    prompt = resolve_questions_prompt(contract.model_dump_json(indent=1), questions, report.notes, graph_slice)
    try:
        answer = run_structured(
            backend,
            prompt,
            QuestionResolveAnswer,
            cwd=worktree,
            timeout=RESOLVE_TIMEOUT,
            on_result=ctx.record("resolve", task.id, roots=[worktree]),
        )
    except VocrError:
        return [], questions

    resolved_by_q: dict[str, tuple[str, str]] = {}
    remaining = [q.strip() for q in answer.remaining_questions if q.strip()]
    for item in answer.answers:
        q = item.question.strip()
        if item.resolved and item.answer.strip() and item.evidence.strip():
            resolved_by_q[q.casefold()] = (item.answer.strip(), item.evidence.strip())
        elif q and all(q.casefold() != r.casefold() for r in remaining):
            remaining.append(q)
    for q in questions:
        if q.casefold() not in resolved_by_q and all(q.casefold() != r.casefold() for r in remaining):
            remaining.append(q)
    if remaining:
        return [], remaining
    feedback_lines = [
        f"Klaerung zu '{q}': {ans} (Beleg: {ev})"
        for q in questions
        for ans, ev in [resolved_by_q[q.casefold()]]
    ]
    return feedback_lines, []


def worker_count(ctx: Ctx, ready: int, override: int | None = None) -> int:
    wanted = override if override is not None else ctx.settings.workers
    if wanted <= 0:
        wanted = 3
    return max(1, min(wanted, ready))


def parallel_hint(ctx: Ctx, tasks: list[Task]) -> str:
    """Simple advisor: claim-disjoint ready tasks can run in parallel."""
    ready = guards.ready_tasks(tasks)
    if not ready:
        stuck = sorted(
            {d for t in tasks if t.status == TaskStatus.planned for d in t.depends_on}
            & {t.id for t in tasks if t.status in {TaskStatus.blocked, TaskStatus.needs_changes}}
        )
        if stuck:
            ids = ", ".join(stuck)
            return f"Keine Task ist bereit: wartet auf {ids}. `vocr run --retry` oder `vocr abort {stuck[0]}`."
        return "Keine Task ist bereit (Abhaengigkeiten muessen erst promotet werden)."
    if len(ready) == 1:
        return "1 Task bereit, laeuft mit 1 Worker."
    files = context.tracked_files(ctx.paths)
    disjoint: list[Task] = []
    for task in ready:
        if all(not guards.claims_overlap(task.scope, other.scope, files) for other in disjoint):
            disjoint.append(task)
    later = len(ready) - len(disjoint)
    measured = measured_speedup(ctx)
    suffix = f" {later} weitere ueberlappen im Scope und laufen danach." if later else ""
    if len(disjoint) == 1:
        return f"{len(ready)} Tasks bereit, Scopes ueberlappen: laufen nacheinander.{suffix}"
    workers = worker_count(ctx, len(disjoint))
    gain = f"gemessen ~{measured[0]:.1f}x schneller ({measured[1]} Wellen)" if measured else "Heuristik, noch keine Messung"
    return (
        f"{len(disjoint)} Tasks konfliktfrei, laufen mit {workers} Worker(n) parallel "
        f"({gain}; je Worker eigener Kontext => mehr Token gesamt).{suffix}"
    )


def measured_speedup(ctx: Ctx) -> tuple[float, int] | None:
    """Median of (sum of worker seconds of a wave / its wall time) over past
    parallel waves; None until there are 3 measurements."""
    seconds_by_task: dict[str, float] = {}
    for event in ctx.ledger.usage_events():
        if event.get("role") == "worker" and event.get("task_id"):
            seconds_by_task[event["task_id"]] = seconds_by_task.get(event["task_id"], 0.0) + float(event.get("seconds") or 0)
    ratios = []
    for event in ctx.ledger.events():
        if event.type != "wave_executed" or int(event.payload.get("workers") or 1) < 2:
            continue
        wall = float(event.payload.get("wall_seconds") or 0)
        busy = sum(seconds_by_task.get(t, 0.0) for t in event.payload.get("tasks") or [])
        if wall > 0 and busy > 0:
            ratios.append(busy / wall)
    if len(ratios) < 3:
        return None
    ratios.sort()
    return max(1.0, ratios[len(ratios) // 2]), len(ratios)


# --------------------------------------------------------------------------- dispatch


def dispatch(ctx: Ctx, task: Task) -> Task:
    if task.worktree and Path(task.worktree).exists():
        return task
    root = ctx.paths.root
    if not gitops.has_commits(root):
        raise VocrError("Das Repo hat noch keinen Commit. Committe zuerst einen Ausgangsstand.")
    gitops.ensure_vocr_excluded(root)
    base_branch = gitops.current_branch(root)
    base_ref = gitops.head(root)
    branch = f"vocr/{task.id}-{short_id()[:4]}"
    path = ctx.paths.worktrees / f"{task.id}-{branch[-4:]}"
    gitops.create_worktree(root, path, branch, base_ref)
    return ctx.ledger.update_task(
        task.id, branch=branch, worktree=str(path), base_ref=base_ref, base_branch=base_branch
    )


# --------------------------------------------------------------------------- review




def review(
    ctx: Ctx,
    task: Task,
    attempt: int,
    worker: BackendResult | None,
    *,
    report: WorkerReport | None = None,
    previous: Review | None = None,
) -> Review:
    assert task.worktree and task.base_ref
    worktree = Path(task.worktree)
    gate: list[str] = []
    if worker is not None and not worker.ok:
        gate.append(f"Worker fehlgeschlagen (exit {worker.exit_code}): {distill(worker.log, 600)}")
    changed = gitops.changed_files(worktree, task.base_ref)
    if not changed:
        gate.append("Keine Aenderungen im Worktree. Der Worker hat nichts umgesetzt.")
    gate += guards.scope_violations(changed, task.scope)
    full_diff = gitops.diff(worktree, task.base_ref)
    gate += guards.scan_secrets(full_diff)
    reviewed_ref = gitops.head(worktree)
    if changed:
        leaks = guards.scan_with_gitleaks(worktree, f"{task.base_ref}..{reviewed_ref}")
        if leaks:
            gate += leaks
    checks = run_checks(task.checks, worktree, ctx.settings.check_timeout)
    gate += [f"Check {c.status}: `{c.command}`\n{distill(c.output, 800)}" for c in checks if c.status != "passed"]
    if gitops.head(worktree) != reviewed_ref:
        gate.append("Ein Check hat selbst committet. Checks duerfen den Stand nicht veraendern.")
    gitops.reset_clean(worktree)  # drop check artefacts so they never reach a commit

    if gate:
        return Review(
            task_id=task.id,
            attempt=attempt,
            decision=Decision.needs_changes,
            summary="Harte Gates nicht bestanden.",
            gate_issues=gate,
            checks=checks,
            changed_files=changed,
            reviewed_ref=reviewed_ref,
        )

    backend = reviewer_backend(ctx.settings)
    contract = contract_for(ctx, task, baseline=[], feedback=[])
    report_text = ""
    if report is not None:
        report_text = json.dumps(report.model_dump(mode="json"), ensure_ascii=False, separators=(",", ":"))
    gates = f"bestanden (Scope ok, keine Secrets, {len(changed)} Datei(en), {len(checks)} Check(s) gruen)"

    def ask(diff_text: str, prev_findings: list[str] | None, full_stat: str) -> ReviewAnswer:
        prompt = review_prompt(
            contract.model_dump_json(),
            checks_text(checks),
            diff_text[:DIFF_CAP],
            len(diff_text) > DIFF_CAP,
            gates=gates,
            worker_report=report_text,
            previous_findings=prev_findings,
            full_stat=full_stat,
        )
        return run_structured(
            backend, prompt, ReviewAnswer, cwd=worktree, timeout=REVIEW_TIMEOUT, on_result=ctx.record("review", task.id, roots=[worktree])
        )

    # Re-review is incremental: reviewed work is settled, the reviewer sees its
    # open findings plus the delta since its last verdict. An incremental
    # "accepted" is confirmed by one final full review before it counts.
    delta = ""
    if previous is not None and previous.reviewed_ref and previous.reviewed_ref != reviewed_ref:
        try:
            delta = gitops.diff(worktree, previous.reviewed_ref)
        except VocrError:
            delta = ""
    final_full = False
    try:
        if delta and previous is not None:
            answer = ask(delta, feedback_from(previous), gitops.diff(worktree, task.base_ref, stat=True))
            if answer.decision == Decision.accepted:
                ctx.echo(f"[{task.id}] Findings behoben, abschliessendes Voll-Review ...", color="cyan")
                answer = ask(full_diff, None, "")
                final_full = True
        else:
            answer = ask(full_diff, None, "")
    except VocrError as exc:
        # A failing reviewer never means "accepted".
        return Review(
            task_id=task.id,
            attempt=attempt,
            decision=Decision.blocked,
            summary=f"KI-Review fehlgeschlagen: {exc}",
            checks=checks,
            changed_files=changed,
            reviewed_ref=reviewed_ref,
            reviewer=backend.name,
        )
    return Review(
        task_id=task.id,
        attempt=attempt,
        decision=answer.decision,
        summary=answer.summary + (" (abschliessendes Voll-Review)" if final_full else ""),
        findings=answer.findings,
        checks=checks,
        changed_files=changed,
        reviewed_ref=reviewed_ref,
        reviewer=backend.name,
        memory_notes=answer.memory_notes,
    )


_ENV_ERROR_RE = re.compile(
    r"command not found|not recognized as an internal or external command|is not recognized as the name of a cmdlet"
    r"|No such file or directory|nicht gefunden|wurde nicht gefunden|ModuleNotFoundError|No module named",
    re.IGNORECASE,
)


def environment_failure(review_result: Review, baseline: list[CheckResult]) -> str | None:
    """A check the worker cannot fix: red before the worker started with the same
    output, or the command/tool itself is missing. Retrying only burns tokens."""
    failed = [c for c in review_result.checks if c.status != "passed"]
    if not failed or review_result.findings:
        return None
    other_gates = [g for g in review_result.gate_issues if not g.startswith("Check ")]
    if other_gates:
        return None
    before = {b.command: distill(b.output, 400) for b in baseline if b.status != "passed"}
    for check in failed:
        # Unchanged red baseline only counts after a second attempt: a task may be meant to fix that check.
        same_as_baseline = review_result.attempt >= 2 and before.get(check.command) == distill(check.output, 400)
        if not (same_as_baseline or _ENV_ERROR_RE.search(check.output or "")):
            return None
    return ", ".join(f"`{c.command}`" for c in failed)


_BASELINE_LOCK = threading.Lock()


def cached_baseline(ctx: Ctx, task: Task, worktree: Path) -> list[CheckResult]:
    """Checks on the untouched base, measured once per (base commit, command).
    Tasks of one wave share a base, so a test suite runs once, not N times."""
    assert task.base_ref
    with _BASELINE_LOCK:
        known: dict[str, CheckResult] = {}
        for event in ctx.ledger.events():
            if event.type == "baseline_recorded" and event.payload.get("base_ref") == task.base_ref:
                result = CheckResult.model_validate(event.payload["result"])
                known[result.command] = result
        missing = [c for c in task.checks if c not in known]
        if missing:
            if gitops.head(worktree) != task.base_ref:
                return [known[c] for c in task.checks if c in known]  # worktree already has work on it
            for result in run_checks(missing, worktree, ctx.settings.check_timeout):
                result = result.model_copy(update={"output": distill(result.output, 800)})
                ctx.ledger.append("baseline_recorded", {"base_ref": task.base_ref, "result": result.model_dump(mode="json")})
                known[result.command] = result
            gitops.reset_clean(worktree)
        return [known[c] for c in task.checks if c in known]


def last_ai_review(ctx: Ctx, task_id: str) -> Review | None:
    """The reviewer's latest verdict on this task (any run), if it still stands open."""
    ai = [r for r in ctx.ledger.reviews(task_id) if r.reviewer]
    if ai and ai[-1].decision == Decision.needs_changes and ai[-1].reviewed_ref:
        return ai[-1]
    return None


def retry_focus(ctx: Ctx, task: Task) -> list[str]:
    """Files a retry needs: named in findings, else what the worker already changed."""
    last = ctx.ledger.last_review(task.id)
    if last is None:
        return []
    named = [f.path for f in last.findings if f.path]
    return sorted(set(named or last.changed_files))[:8]


def feedback_from(review_result: Review) -> list[str]:
    items = list(review_result.gate_issues)
    for finding in review_result.findings:
        where = f"{finding.path}:{finding.line}" if finding.path and finding.line else (finding.path or "")
        items.append(f"[{finding.severity}] {where} {finding.body}".replace("  ", " ").strip())
    if not items and review_result.decision != Decision.accepted:
        items.append(review_result.summary)
    return items


# --------------------------------------------------------------------------- run one task


def run_task(ctx: Ctx, task: Task) -> Task:
    """Run worker attempts until accepted, blocked, or retries are exhausted."""
    tag = f"[{task.id}]"
    task = dispatch(ctx, task)
    worktree = Path(task.worktree or "")
    task = ctx.ledger.update_task(task.id, status=TaskStatus.running)
    ctx.echo(f"{tag} Worktree: {worktree}", color="cyan")

    last = ctx.ledger.last_review(task.id)
    feedback = feedback_from(last) if last and last.decision != Decision.accepted else []
    baseline: list[CheckResult] = []
    if ctx.settings.baseline_checks and task.checks:
        baseline = cached_baseline(ctx, task, worktree)
        failing = [b.command for b in baseline if b.status != "passed"]
        if failing and task.attempts == 0:
            ctx.echo(f"{tag} Baseline: bereits rot vor Start: {', '.join(failing)}", color="yellow")

    backend = worker_backend(ctx.settings)
    max_attempts = ctx.settings.max_retries + 1
    result_review: Review | None = None
    task_tokens = 0
    resolve_rounds = 0
    resolved_question_sets: set[tuple[str, ...]] = set()
    for attempt_index in range(max_attempts):
        if backends.STOP.is_set():
            raise VocrError("Lauf abgebrochen.")
        attempt = task.attempts + 1
        if attempt_index == 1 and ctx.settings.cost_mode == "sparsam":
            backend = worker_backend(ctx.settings, escalate=True)  # cheap try failed: orchestrator steps up once
        task = ctx.ledger.update_task(task.id, attempts=attempt)
        contract = contract_for(ctx, task, baseline=baseline, feedback=feedback)
        scope_policy, graph_slice = write_handoff(ctx, task, contract, focus=retry_focus(ctx, task) if feedback else None)
        prompt = worker_prompt(contract, scope_policy, graph_slice, mode=ctx.settings.prompt_mode)
        ctx.echo(f"{tag} Versuch {attempt}: {backend.name} arbeitet ...", color="cyan")
        worker, used = _work(ctx, backend, task, worktree, prompt, graph_slice, retry_focus(ctx, task) if feedback else None)
        task_tokens += used
        report = parse_worker_report(worker.text)
        if report is not None:
            ctx.ledger.append(
                "worker_reported",
                {"task_id": task.id, "attempt": attempt, **report.model_dump(mode="json")},
            )
        gitops.commit_all(worktree, f"vocr: {task.id} {task.title} (Versuch {attempt})")
        changed = gitops.changed_files(worktree, task.base_ref or "HEAD")

        if not worker.ok and not changed:
            result_review = Review(
                task_id=task.id,
                attempt=attempt,
                decision=Decision.blocked,
                summary=f"Worker ist fehlgeschlagen ohne Aenderungen (exit {worker.exit_code}).",
                gate_issues=[distill(worker.log, 1200)],
                questions=report.questions if report else [],
            )
            ctx.ledger.append("review_recorded", result_review)
            break

        # A blocked report with changes goes through gates and review anyway (log
        # and cross-check): "could not run the checks myself" must not stop work
        # VOCR verifies itself. Only a blocked report without changes stops here.
        if worker.ok and report is not None and report.status == WorkerStatus.blocked and not changed:
            result_review = Review(
                task_id=task.id,
                attempt=attempt,
                decision=Decision.blocked,
                summary=report.summary or "Worker meldete blocked.",
                changed_files=changed,
                questions=report.questions,
            )
            ctx.ledger.append("review_recorded", result_review)
            break

        if worker.ok and report is not None and report.status == WorkerStatus.needs_info and not changed:
            q_list = [q.strip() for q in report.questions if q.strip()]
            q_key = tuple(q.casefold() for q in q_list)
            can_resolve = (
                bool(q_list)
                and resolve_rounds < MAX_QUESTION_RESOLVE_ROUNDS
                and q_key not in resolved_question_sets
                and attempt_index + 1 < max_attempts
            )
            if can_resolve:
                resolve_rounds += 1
                resolved_question_sets.add(q_key)
                ctx.echo(f"{tag} Pruefe {len(q_list)} Worker-Rueckfrage(n) selbststaendig ...", color="cyan")
                resolved_lines, remaining = resolve_worker_questions(
                    ctx, task, contract, report, graph_slice, worktree
                )
                if resolved_lines and not remaining:
                    ctx.ledger.append(
                        "questions_resolved",
                        {"task_id": task.id, "attempt": attempt, "resolutions": resolved_lines},
                    )
                    feedback = list(feedback) + resolved_lines
                    ctx.echo(f"{tag} Rueckfragen belegt beantwortet, neuer Versuch.", color="green")
                    continue
                questions_out = remaining or q_list
                ctx.ledger.append(
                    "questions_escalated",
                    {"task_id": task.id, "attempt": attempt, "questions": questions_out},
                )
            else:
                questions_out = q_list
            summary = report.summary or "Worker braucht Klaerung vor der Umsetzung."
            result_review = Review(
                task_id=task.id,
                attempt=attempt,
                decision=Decision.blocked,
                summary=summary,
                questions=questions_out,
            )
            ctx.ledger.append("review_recorded", result_review)
            break

        ctx.echo(f"{tag} Pruefe Gates und Review ...", color="cyan")
        result_review = review(ctx, task, attempt, worker, report=report, previous=last_ai_review(ctx, task.id))
        if report is not None and report.questions and result_review.decision != Decision.accepted:
            result_review = result_review.model_copy(update={"questions": report.questions})
        env_problem = environment_failure(result_review, baseline) if result_review.decision == Decision.needs_changes else None
        if env_problem:
            result_review = result_review.model_copy(
                update={
                    "decision": Decision.blocked,
                    "summary": f"Umgebungsproblem, kein Code-Problem: {env_problem} scheitert unabhaengig vom Worker "
                    "(Befehl fehlt oder war schon vor dem Start rot). Umgebung pruefen, dann `vocr run --retry`.",
                }
            )
        ctx.ledger.append("review_recorded", result_review)
        if result_review.decision in {Decision.accepted, Decision.blocked}:
            break

        factor = ctx.settings.token_budget_factor
        if factor > 0 and attempt_index + 1 < max_attempts:
            median = ctx.ledger.median_worker_tokens()
            if median and median > 0 and task_tokens > factor * median:
                limit = int(factor * median)
                ctx.ledger.append(
                    "budget_stopped",
                    {"task_id": task.id, "attempt": attempt, "task_tokens": task_tokens, "limit": limit},
                )
                ctx.echo(
                    f"{tag} Token-Budget erreicht ({task_tokens} > {limit} Token), weitere Retries gestoppt.",
                    color="yellow",
                )
                break

        feedback = feedback_from(result_review)
        ctx.echo(f"{tag} needs_changes: {len(feedback)} Punkt(e), neuer Versuch.", color="yellow")

    assert result_review is not None
    status = {
        Decision.accepted: TaskStatus.accepted,
        Decision.blocked: TaskStatus.blocked,
        Decision.needs_changes: TaskStatus.needs_changes,
    }[result_review.decision]
    task = ctx.ledger.update_task(task.id, status=status)
    color = {"accepted": "green", "blocked": "red"}.get(status.value, "yellow")
    ctx.echo(f"{tag} {status.value}: {result_review.summary}", color=color)
    return task


def _book_worker(ctx: Ctx, task: Task, worker: BackendResult, roots: list[Path], slice_text: str) -> None:
    ctx.ledger.record_usage(
        task_id=task.id, role="worker", backend=worker.backend, usage=worker.usage, seconds=worker.duration_seconds
    )
    sessions.record(ctx.paths, task_id=task.id, role="worker", result=worker, roots=roots, slice_text=slice_text)


def _work(
    ctx: Ctx, backend, task: Task, worktree: Path, prompt: str, graph_slice: str, focus: list[str] | None
) -> tuple[BackendResult, int]:
    """One worker turn. normal: in the task worktree. strict: in a sealed stub
    workspace that only holds what the orchestrator hands over."""
    if ctx.settings.isolation != "strict":
        worker = _run_worker_with_heartbeat(ctx, backend, task, worktree, prompt)
        _book_worker(ctx, task, worker, [worktree], graph_slice)
        return worker, worker.usage.total
    return _work_strict(ctx, backend, task, worktree, prompt, graph_slice, focus)


def _strict_files(ctx: Ctx, task: Task, focus: list[str] | None, extra: list[str]) -> tuple[list[str], list[str]]:
    query = task.context_query or context.infer_query(task.title)
    ranked = context.select_files(ctx.paths, query, scope=task.scope, files=30)
    editable = [f for f in ranked if guards.path_in_scope(f, task.scope)]
    full = list(dict.fromkeys([*(focus or []), *editable[:8], *extra]))
    return full, [f for f in ranked if f not in full]


def _work_strict(
    ctx: Ctx, backend, task: Task, worktree: Path, prompt: str, graph_slice: str, focus: list[str] | None
) -> tuple[BackendResult, int]:
    from vocr import stubs

    extra: list[str] = []
    tokens = 0
    worker: BackendResult | None = None
    rounds = ctx.settings.isolation_expand_rounds
    for round_index in range(rounds + 1):
        full, stub = _strict_files(ctx, task, focus, extra)
        workspace = Path(tempfile.mkdtemp(prefix=f"vocr-{task.id}-"))
        try:
            manifest = stubs.build_stub_workspace(worktree, workspace, full, stub)
            handoff = worktree / ".vocr"
            if handoff.is_dir():
                shutil.copytree(handoff, workspace / ".vocr", dirs_exist_ok=True)
            listing = (
                "\n# WORKSPACE (sealed)\n"
                f"Full files: {', '.join(manifest.get('full', [])) or '(none)'}\n"
                f"Skeleton files (signatures only): {', '.join(manifest.get('stub', [])) or '(none)'}\n"
                "New files inside the scope may be created.\n"
            )
            worker = _run_worker_with_heartbeat(ctx, backend, task, workspace, prompt + listing)
            _book_worker(ctx, task, worker, [workspace], graph_slice)
            tokens += worker.usage.total
            changes, stub_edits = stubs.collect_changes(workspace, manifest)
            stubs.apply_changes(worktree, changes)
        finally:
            shutil.rmtree(workspace, ignore_errors=True)
        report = parse_worker_report(worker.text)
        wanted = [*(report.context_requests if report else []), *stub_edits]
        if not wanted or not worker.ok or round_index == rounds:
            break
        new = [f for f in context.expand_symbols(ctx.paths, wanted) if f not in full]
        if not new:
            break
        ctx.ledger.append("context_expanded", {"task_id": task.id, "round": round_index + 1, "files": new})
        ctx.echo(f"[{task.id}] Mehr Kontext angefordert, nachgeladen: {', '.join(new[:6])}", color="cyan")
        extra += new
    assert worker is not None
    return worker, tokens


def _run_worker_with_heartbeat(ctx: Ctx, backend, task: Task, worktree: Path, prompt: str) -> BackendResult:
    done = threading.Event()
    started = time.monotonic()

    def heartbeat() -> None:
        while not done.wait(60):
            ctx.echo(f"[{task.id}] arbeitet seit {int(time.monotonic() - started) // 60} min ...")

    if not ui.fancy():  # the spinner shows elapsed time in a real terminal
        threading.Thread(target=heartbeat, daemon=True).start()
    try:
        return backend.run(prompt, cwd=worktree, mode="write", timeout=ctx.settings.timeout)
    finally:
        done.set()


# --------------------------------------------------------------------------- run many


def select_runnable(ctx: Ctx, task_ids: list[str] | None, retry: bool) -> list[Task]:
    tasks = ctx.ledger.tasks()
    if task_ids:
        selected = [ctx.ledger.task(task_id) for task_id in task_ids]
        for task in selected:
            if task.status in {TaskStatus.promoted, TaskStatus.aborted}:
                raise VocrError(f"{task.id} ist {task.status.value} und kann nicht mehr laufen.")
            if task.status == TaskStatus.accepted:
                raise VocrError(f"{task.id} ist bereits accepted. `vocr promote {task.id}` oder `vocr abort {task.id}`.")
            by_id = {t.id: t for t in tasks}
            open_deps = [d for d in task.depends_on if d not in by_id or by_id[d].status != TaskStatus.promoted]
            if open_deps:
                raise VocrError(f"{task.id} wartet auf {', '.join(open_deps)} (erst promoten).")
        ready = selected
    else:
        ready = guards.ready_tasks(tasks)
        if retry:
            ready += [t for t in tasks if t.status in {TaskStatus.needs_changes, TaskStatus.blocked}]
    # Safety net: even if the plan was edited, never run overlapping scopes together.
    files = context.tracked_files(ctx.paths)
    disjoint: list[Task] = []
    for task in ready:
        if all(not guards.claims_overlap(task.scope, other.scope, files) for other in disjoint):
            disjoint.append(task)
    return disjoint


def run_many(ctx: Ctx, tasks: list[Task], workers: int | None = None) -> list[Task]:
    if not tasks:
        return []
    context.refresh_graph(ctx.paths)
    count = worker_count(ctx, len(tasks), workers)
    label = f"{len(tasks)} Task(s), {count} Worker" if len(tasks) > 1 else f"{tasks[0].id} in Arbeit"
    original_echo = ctx.echo
    with ui.spinner(label, persist=False) as spin:
        if spin.enabled:
            ctx.echo = lambda message="", color=None, **_: spin.print(message, color)
        try:
            if count == 1:
                return [_safe_run(ctx, task) for task in tasks]
            results: list[Task] = []
            wave_started = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
                futures = []
                for index, task in enumerate(tasks):
                    futures.append(pool.submit(_safe_run, ctx, task))
                    if index == 0 and len(tasks) > 1:
                        time.sleep(WARMUP_STAGGER)
                try:
                    for future in concurrent.futures.as_completed(futures):
                        results.append(future.result())
                except BaseException:
                    backends.STOP.set()  # siblings stop their CLIs and start no new calls
                    raise
            ctx.ledger.append(
                "wave_executed",
                {"workers": count, "tasks": [t.id for t in tasks], "wall_seconds": round(time.monotonic() - wave_started, 1)},
            )
            return results
        finally:
            ctx.echo = original_echo


def _safe_run(ctx: Ctx, task: Task) -> Task:
    """One crashing task must not take down its siblings or leave it 'running'."""
    try:
        return run_task(ctx, task)
    except Exception as exc:  # noqa: BLE001
        ctx.echo(f"[{task.id}] Abbruch: {exc}", color="red")
        ctx.ledger.append(
            "review_recorded",
            Review(task_id=task.id, attempt=task.attempts, decision=Decision.blocked, summary=f"VOCR-Fehler: {exc}"),
        )
        return ctx.ledger.update_task(task.id, status=TaskStatus.blocked)


def recover_stale(ctx: Ctx) -> list[str]:
    """Tasks left 'running' by a killed vocr process become blocked (retryable).

    Orphaned worker CLIs of that process are killed first, then the half-done
    worktree is reset so nothing unreviewed lingers.
    """
    killed = backends.kill_orphans(ctx.paths.home / "workers")
    if killed:
        ctx.echo(f"{killed} verwaiste Worker-Prozess(e) beendet.", color="yellow")
    stale = [t for t in ctx.ledger.tasks() if t.status == TaskStatus.running]
    for task in stale:
        if task.worktree and Path(task.worktree).exists():
            try:
                gitops.reset_clean(Path(task.worktree))
            except VocrError:
                pass
        ctx.ledger.update_task(task.id, status=TaskStatus.blocked)
    return [t.id for t in stale]


# --------------------------------------------------------------------------- promote / abort


def promote_check(ctx: Ctx, task: Task) -> Review:
    """Every reason promote must refuse. Returns the accepted review."""
    if task.status != TaskStatus.accepted:
        raise VocrError(f"{task.id} ist {task.status.value}. Promote braucht ein accepted Review.")
    last = ctx.ledger.last_review(task.id)
    if last is None or last.decision != Decision.accepted:
        raise VocrError(f"{task.id} hat kein accepted Review.")
    if not task.branch or not task.worktree or not task.base_branch:
        raise VocrError(f"{task.id} hat keinen Branch/Worktree.")
    worktree = Path(task.worktree)
    if worktree.exists() and not gitops.is_clean(worktree):
        raise VocrError(f"{task.id}: Worktree hat ungespeicherte Aenderungen nach dem Review.")
    branch_head = gitops.git(ctx.paths.root, "rev-parse", task.branch)
    if branch_head != last.reviewed_ref:
        raise VocrError(f"{task.id}: Branch wurde nach dem Review veraendert. Erneut `vocr run {task.id}`.")
    root = ctx.paths.root
    if gitops.current_branch(root) != task.base_branch:
        raise VocrError(f"Checke zuerst '{task.base_branch}' aus (aktuell: {gitops.current_branch(root)}).")
    if not gitops.is_clean(root):
        raise VocrError("Dein Haupt-Worktree hat uncommittete Aenderungen. Erst committen oder stashen.")
    return last


def promote(ctx: Ctx, task: Task, *, allow_slow_checks: bool = True) -> str:
    # Holding the run lock excludes a concurrent run and a second promote.
    with RunLock(ctx):
        return _promote_locked(ctx, ctx.ledger.task(task.id), allow_slow_checks=allow_slow_checks)


def _promote_locked(ctx: Ctx, task: Task, *, allow_slow_checks: bool) -> str:
    last = promote_check(ctx, task)
    root = ctx.paths.root
    assert task.branch and task.worktree
    if gitops.ahead_count(root, "HEAD", task.branch) == 0:
        raise VocrError(f"{task.branch} enthaelt nichts Neues gegenueber HEAD.")
    base_moved = gitops.head(root) != task.base_ref
    if base_moved and task.checks and not allow_slow_checks:
        raise VocrError(
            f"Die Basis hat sich seit dem Review bewegt; die Checks muessen auf dem Merge-Ergebnis laufen. "
            f"Bitte im Terminal: `vocr promote {task.id}`."
        )
    ok, message = gitops.merge_no_commit(root, task.branch)
    if not ok:
        raise VocrError(f"Merge-Konflikt, nichts veraendert. `vocr abort {task.id}` und neu planen.\n{message[-800:]}")
    try:
        if base_moved and task.checks:
            # The review saw the old base; verify the merged result before committing.
            ctx.echo("Basis hat sich seit dem Review bewegt, pruefe Checks auf dem Merge-Ergebnis ...", color="yellow")
            failed = [c for c in run_checks(task.checks, root, ctx.settings.check_timeout) if c.status != "passed"]
            if failed:
                raise VocrError(
                    "Checks schlagen nach dem Merge fehl, Merge abgebrochen: " + ", ".join(c.command for c in failed)
                )
        sha = gitops.finish_merge(root, f"vocr: promote {task.id} {task.title}")
    except BaseException:
        gitops.abort_merge(root)  # never leave a half merge behind (errors, Ctrl+C, killed host)
        raise
    ctx.ledger.update_task(task.id, status=TaskStatus.promoted)
    ctx.ledger.append("task_promoted", {"task_id": task.id, "branch": task.branch, "merge_commit": sha})
    if ctx.settings.project_memory:
        ProjectMemory(ctx.paths.memory).add(task.id, last.memory_notes, last.changed_files, title=task.title)
    gitops.remove_worktree(root, Path(task.worktree), task.branch, delete_branch=True, worktrees_root=ctx.paths.worktrees)
    return sha


def shown_status(task: Task, run_active: bool) -> str:
    """'running' without a live run means the run died: say so instead of lying."""
    if task.status == TaskStatus.running and not run_active:
        return "abgebrochen"
    return task.status.value


def require_idle(ctx: Ctx, action: str) -> None:
    pid = active_run_pid(ctx)
    if pid and pid != os.getpid():
        raise VocrError(f"Ein `vocr run` laeuft gerade (PID {pid}). {action} erst, wenn er fertig ist.")


def abort(ctx: Ctx, task: Task) -> None:
    require_idle(ctx, "Abbrechen")
    if task.status == TaskStatus.promoted:
        raise VocrError(f"{task.id} ist bereits promotet.")
    if task.worktree:
        gitops.remove_worktree(ctx.paths.root, Path(task.worktree), task.branch, delete_branch=True, worktrees_root=ctx.paths.worktrees)
    ctx.ledger.update_task(task.id, status=TaskStatus.aborted)


def clean(ctx: Ctx) -> list[str]:
    """Remove worktrees of finished tasks and orphaned worktree folders."""
    require_idle(ctx, "Aufraeumen")
    removed: list[str] = []
    live = set()
    for task in ctx.ledger.tasks():
        if not task.worktree:
            continue
        if task.status in {TaskStatus.promoted, TaskStatus.aborted}:
            if Path(task.worktree).exists():
                gitops.remove_worktree(ctx.paths.root, Path(task.worktree), task.branch, delete_branch=True, worktrees_root=ctx.paths.worktrees)
                removed.append(task.worktree)
        else:
            live.add(Path(task.worktree).resolve())
    if ctx.paths.worktrees.exists():
        for folder in ctx.paths.worktrees.iterdir():
            if folder.is_dir() and folder.resolve() not in live:
                gitops.remove_worktree(ctx.paths.root, folder, None, delete_branch=False, worktrees_root=ctx.paths.worktrees)
                removed.append(str(folder))
    gitops.git_ok(ctx.paths.root, "worktree", "prune")
    return removed


# --------------------------------------------------------------------------- run lock


def pid_alive(pid: int) -> bool:  # used for diagnostics only
    if pid <= 0:
        return False
    if os.name == "nt":
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return False
        try:
            code = ctypes.c_ulong()
            kernel32.GetExitCodeProcess(handle, ctypes.byref(code))
            return code.value == 259  # STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _try_lock(handle) -> bool:
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


def _unlock(handle) -> None:
    try:
        if os.name == "nt":
            import msvcrt

            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass


def _lock_path(ctx: Ctx) -> Path:
    return ctx.paths.home / "run.lock"


def active_run_pid(ctx: Ctx) -> int | None:
    """The OS lock is the truth (released automatically when a process dies,
    no stale PID problem); run.pid is only information."""
    path = _lock_path(ctx)
    if not path.exists():
        return None
    if _HELD.get(str(path)):
        return os.getpid()
    try:
        with path.open("a+b") as handle:
            if _try_lock(handle):
                _unlock(handle)
                return None
    except OSError:
        return None
    try:
        return int(ctx.paths.run_pid.read_text(encoding="utf-8").strip() or 0) or -1
    except (OSError, ValueError):
        return -1


_HELD: dict[str, object] = {}


class RunLock:
    """Only one `vocr run` per repo: protects stale-task recovery and worktrees."""

    def __init__(self, ctx: Ctx) -> None:
        self.ctx = ctx
        self.handle = None

    def __enter__(self) -> "RunLock":
        self.ctx.paths.home.mkdir(parents=True, exist_ok=True)
        path = _lock_path(self.ctx)
        if _HELD.get(str(path)):
            return self  # re-entrant within one process (vision -> run)
        handle = path.open("a+b")
        if not _try_lock(handle):
            handle.close()
            other = active_run_pid(self.ctx)
            raise VocrError(f"Es laeuft bereits ein `vocr run` (PID {other}). `vocr status` zeigt den Fortschritt.")
        self.handle = handle
        _HELD[str(path)] = handle
        self.ctx.paths.run_pid.write_text(str(os.getpid()), encoding="utf-8")
        backends.STOP.clear()
        backends.PID_DIR = self.ctx.paths.home / "workers"
        return self

    def __exit__(self, *exc: object) -> None:
        if self.handle is None:
            return
        _HELD.pop(str(_lock_path(self.ctx)), None)
        backends.PID_DIR = None
        try:
            self.ctx.paths.run_pid.unlink(missing_ok=True)
        except OSError:
            pass
        _unlock(self.handle)
        self.handle.close()
