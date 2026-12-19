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
import threading
import time
from pathlib import Path

from vocr import context, gitops, guards, ui
from vocr.backends import reviewer_backend, run_process, run_structured, worker_backend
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
    short_id,
)
from vocr.prompts import WORKER_PROMPT, ReviewAnswer, review_prompt, task_markdown

DIFF_CAP = 60_000
REVIEW_TIMEOUT = 1200
WARMUP_STAGGER = 2.0  # first worker warms the prompt cache, siblings start shortly after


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


def write_handoff(ctx: Ctx, task: Task, contract: TaskContract) -> None:
    """Contract, scope policy and untrusted context are physically separate files."""
    assert task.worktree
    handoff = Path(task.worktree) / ".vocr"
    handoff.mkdir(parents=True, exist_ok=True)
    (handoff / "VOCR_TASK.json").write_text(contract.model_dump_json(indent=2), encoding="utf-8")
    (handoff / "VOCR_TASK.md").write_text(task_markdown(task, contract.goal), encoding="utf-8")
    scope = {
        "task_id": task.id,
        "allowed_globs": task.scope,
        "denied": [".git/**", ".vocr/**", ".env", "secrets"],
        "note": "Changed files outside allowed_globs fail the VOCR scope gate.",
    }
    (handoff / "scope.json").write_text(json.dumps(scope, indent=2), encoding="utf-8")
    memory_brief, boosts = "", None
    if ctx.settings.project_memory:
        memory = ProjectMemory(ctx.paths.memory)
        memory_brief = memory.brief(task.context_query or task.title)
        boosts = memory.file_boosts(task.context_query or task.title)
    pack = context.build_context_pack(
        ctx.paths,
        task.context_query or context.infer_query(task.title),
        files=ctx.settings.context_files,
        span_tokens=ctx.settings.context_span_tokens,
        boosts=boosts,
        extra=memory_brief,
    )
    (handoff / "CONTEXT_PACK.txt").write_text(pack, encoding="utf-8")


def worker_count(ctx: Ctx, ready: int, override: int | None = None) -> int:
    wanted = override if override is not None else ctx.settings.workers
    if wanted <= 0:
        wanted = 3
    return max(1, min(wanted, ready))


def parallel_hint(ctx: Ctx, tasks: list[Task]) -> str:
    """Simple advisor: claim-disjoint ready tasks can run in parallel."""
    ready = guards.ready_tasks(tasks)
    if not ready:
        return "Keine Task ist bereit (Abhaengigkeiten muessen erst promotet werden)."
    workers = worker_count(ctx, len(ready))
    if len(ready) == 1:
        return "1 Task bereit, laeuft mit 1 Worker."
    return (
        f"{len(ready)} Tasks bereit und konfliktfrei, laufen mit {workers} Worker(n) parallel "
        f"(~{100 - 100 // workers}% schneller, je Worker eigener Kontext => mehr Token gesamt)."
    )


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


def review(ctx: Ctx, task: Task, attempt: int, worker: BackendResult | None) -> Review:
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
    truncated = len(full_diff) > DIFF_CAP
    contract = contract_for(ctx, task, baseline=[], feedback=[])
    prompt = review_prompt(contract.model_dump_json(indent=1), checks_text(checks), full_diff[:DIFF_CAP], truncated)
    try:
        answer = run_structured(
            backend, prompt, ReviewAnswer, cwd=worktree, timeout=REVIEW_TIMEOUT, on_result=ctx.record("review", task.id)
        )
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
        summary=answer.summary,
        findings=answer.findings,
        checks=checks,
        changed_files=changed,
        reviewed_ref=reviewed_ref,
        reviewer=backend.name,
        memory_notes=answer.memory_notes,
    )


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
    if ctx.settings.baseline_checks and task.checks and task.attempts == 0:
        baseline = run_checks(task.checks, worktree, ctx.settings.check_timeout)
        gitops.reset_clean(worktree)
        failing = [b.command for b in baseline if b.status != "passed"]
        if failing:
            ctx.echo(f"{tag} Baseline: bereits rot vor Start: {', '.join(failing)}", color="yellow")

    backend = worker_backend(ctx.settings)
    max_attempts = ctx.settings.max_retries + 1
    result_review: Review | None = None
    for _ in range(max_attempts):
        attempt = task.attempts + 1
        task = ctx.ledger.update_task(task.id, attempts=attempt)
        write_handoff(ctx, task, contract_for(ctx, task, baseline=baseline, feedback=feedback))
        ctx.echo(f"{tag} Versuch {attempt}: {backend.name} arbeitet ...", color="cyan")
        worker = _run_worker_with_heartbeat(ctx, backend, task, worktree)
        ctx.ledger.record_usage(
            task_id=task.id, role="worker", backend=worker.backend, usage=worker.usage, seconds=worker.duration_seconds
        )
        gitops.commit_all(worktree, f"vocr: {task.id} {task.title} (Versuch {attempt})")

        if not worker.ok and not gitops.changed_files(worktree, task.base_ref or "HEAD"):
            result_review = Review(
                task_id=task.id,
                attempt=attempt,
                decision=Decision.blocked,
                summary=f"Worker ist fehlgeschlagen ohne Aenderungen (exit {worker.exit_code}).",
                gate_issues=[distill(worker.log, 1200)],
            )
            ctx.ledger.append("review_recorded", result_review)
            break

        ctx.echo(f"{tag} Pruefe Gates und Review ...", color="cyan")
        result_review = review(ctx, task, attempt, worker)
        ctx.ledger.append("review_recorded", result_review)
        if result_review.decision in {Decision.accepted, Decision.blocked}:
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


def _run_worker_with_heartbeat(ctx: Ctx, backend, task: Task, worktree: Path) -> BackendResult:
    done = threading.Event()
    started = time.monotonic()

    def heartbeat() -> None:
        while not done.wait(60):
            ctx.echo(f"[{task.id}] arbeitet seit {int(time.monotonic() - started) // 60} min ...")

    if not ui.fancy():  # the spinner shows elapsed time in a real terminal
        threading.Thread(target=heartbeat, daemon=True).start()
    try:
        return backend.run(WORKER_PROMPT, cwd=worktree, mode="write", timeout=ctx.settings.timeout)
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
            with concurrent.futures.ThreadPoolExecutor(max_workers=count) as pool:
                futures = []
                for index, task in enumerate(tasks):
                    futures.append(pool.submit(_safe_run, ctx, task))
                    if index == 0 and len(tasks) > 1:
                        time.sleep(WARMUP_STAGGER)
                for future in concurrent.futures.as_completed(futures):
                    results.append(future.result())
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
    """Tasks left 'running' by a killed vocr process become blocked (retryable)."""
    stale = [t for t in ctx.ledger.tasks() if t.status == TaskStatus.running]
    for task in stale:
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
    require_idle(ctx, "Promote")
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
        return self

    def __exit__(self, *exc: object) -> None:
        if self.handle is None:
            return
        _HELD.pop(str(_lock_path(self.ctx)), None)
        try:
            self.ctx.paths.run_pid.unlink(missing_ok=True)
        except OSError:
            pass
        _unlock(self.handle)
        self.handle.close()
