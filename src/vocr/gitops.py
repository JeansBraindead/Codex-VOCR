"""All git and worktree operations VOCR performs.

Every task runs in its own worktree on its own branch `vocr/<task>-<rand>`.
VOCR (not the worker) commits the worker's changes, so the reviewed state is
always an exact commit and promote can verify it was not changed afterwards.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

from vocr.config import VocrError

_FALLBACK_IDENTITY = {
    "GIT_AUTHOR_NAME": "VOCR",
    "GIT_AUTHOR_EMAIL": "vocr@localhost",
    "GIT_COMMITTER_NAME": "VOCR",
    "GIT_COMMITTER_EMAIL": "vocr@localhost",
}


GIT_TIMEOUT = 300
# Never prompt (gpg pinentry, credentials) and never sign VOCR's own commits.
_BASE = ["git", "-c", "core.quotepath=off", "-c", "commit.gpgsign=false"]


def git(cwd: Path, *args: str, check: bool = True, env: dict | None = None) -> str:
    try:
        result = subprocess.run(
            [*_BASE, *args],
            cwd=cwd,
            text=True,
            encoding="utf-8",
            errors="replace",
            capture_output=True,
            stdin=subprocess.DEVNULL,
            check=False,
            timeout=GIT_TIMEOUT,
            env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **(env or {})},
        )
    except subprocess.TimeoutExpired as exc:
        raise VocrError(f"git {' '.join(args)} haengt seit {GIT_TIMEOUT}s und wurde abgebrochen.") from exc
    except OSError as exc:
        raise VocrError("Git ist nicht installiert oder nicht im PATH.") from exc
    if check and result.returncode != 0:
        message = (result.stderr or result.stdout).strip()
        raise VocrError(f"git {' '.join(args)} fehlgeschlagen: {message}")
    return result.stdout.strip()


def git_ok(cwd: Path, *args: str) -> bool:
    try:
        return (
            subprocess.run(
                [*_BASE, *args], cwd=cwd, capture_output=True, stdin=subprocess.DEVNULL, check=False, timeout=GIT_TIMEOUT
            ).returncode
            == 0
        )
    except (OSError, subprocess.TimeoutExpired):
        return False


def head(cwd: Path) -> str:
    return git(cwd, "rev-parse", "HEAD")


def current_branch(cwd: Path) -> str:
    branch = git(cwd, "branch", "--show-current")
    if not branch:
        raise VocrError("HEAD ist detached. Checke einen Branch aus, bevor VOCR arbeitet.")
    return branch


def has_commits(cwd: Path) -> bool:
    return git_ok(cwd, "rev-parse", "--verify", "HEAD")


def is_clean(cwd: Path) -> bool:
    """Tracked files only: untracked files never block VOCR."""
    return git(cwd, "status", "--porcelain", "--untracked-files=no") == ""


# VOCR state plus build artefacts that checks create inside worktrees; never
# part of a task diff even if the project has no .gitignore for them.
EXCLUDE_PATTERNS = [".vocr/", "__pycache__/", "*.py[cod]", ".pytest_cache/", ".mypy_cache/", ".ruff_cache/"]


def ensure_vocr_excluded(root: Path) -> None:
    """VOCR state and worker handoff files live in `.vocr/` and must never be
    committed, in the main repo or in any worktree (they share info/exclude)."""
    common = Path(git(root, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = (root / common).resolve()
    exclude = common / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text(encoding="utf-8") if exclude.exists() else ""
    missing = [p for p in EXCLUDE_PATTERNS if p not in existing.splitlines()]
    if missing:
        with exclude.open("a", encoding="utf-8") as handle:
            if existing and not existing.endswith("\n"):
                handle.write("\n")
            handle.write("# added by vocr\n" + "\n".join(missing) + "\n")


def create_worktree(root: Path, path: Path, branch: str, base_ref: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        raise VocrError(f"Worktree-Pfad existiert bereits: {path}. `vocr clean` raeumt auf.")
    git(root, "worktree", "add", "-b", branch, str(path), base_ref)


def remove_worktree(root: Path, path: Path, branch: str | None, *, delete_branch: bool, worktrees_root: Path) -> None:
    """Only ever deletes folders inside VOCR's own worktree directory."""
    path = path.resolve()
    inside = path.is_relative_to(worktrees_root.resolve()) and path != worktrees_root.resolve()
    if not inside:
        raise VocrError(f"Verweigert: {path} liegt nicht im VOCR-Worktree-Ordner {worktrees_root}.")
    if path.exists():
        if not git_ok(root, "worktree", "remove", "--force", str(path)):
            shutil.rmtree(path, ignore_errors=True)
    git_ok(root, "worktree", "prune")
    if delete_branch and branch and git_ok(root, "rev-parse", "--verify", branch):
        git_ok(root, "branch", "-D", branch)


def _identity_env(cwd: Path) -> dict | None:
    if git(cwd, "config", "user.email", check=False) and git(cwd, "config", "user.name", check=False):
        return None
    return _FALLBACK_IDENTITY


def commit_all(worktree: Path, message: str) -> str | None:
    """Commit every change in the worktree. Returns the new sha or None if nothing changed."""
    git(worktree, "add", "--all")
    if git(worktree, "diff", "--cached", "--name-only") == "":
        return None
    git(worktree, "commit", "--no-verify", "-m", message, env=_identity_env(worktree))
    return head(worktree)


def changed_files(worktree: Path, base_ref: str) -> list[str]:
    """Every touched path. --no-renames: a move shows as delete + add, so moving
    an out-of-scope or secret file INTO the scope cannot hide its origin."""
    out = git(worktree, "diff", "--name-only", "--no-renames", "-z", f"{base_ref}..HEAD")
    return [item.replace("\\", "/") for item in out.split("\0") if item.strip()]


def diff(worktree: Path, base_ref: str, *, stat: bool = False) -> str:
    args = ["diff", "--stat"] if stat else ["diff", "--unified=3"]
    return git(worktree, *args, "--no-renames", f"{base_ref}..HEAD")


def reset_clean(worktree: Path) -> None:
    """Drop everything not committed (check artefacts) before the next worker run.
    Ignored files (.vocr/ handoff, installed deps) are kept."""
    git(worktree, "reset", "--hard", "-q", "HEAD")
    git(worktree, "clean", "-fdq")


def ahead_count(root: Path, base: str, branch: str) -> int:
    return int(git(root, "rev-list", "--count", f"{base}..{branch}") or 0)


def merge_no_commit(root: Path, branch: str) -> tuple[bool, str]:
    """Start a --no-ff --no-commit merge. On conflict the merge is aborted and
    the repo is left exactly as before."""
    try:
        git(root, "merge", "--no-ff", "--no-commit", branch)
    except VocrError as exc:
        git_ok(root, "merge", "--abort")
        return False, str(exc)
    return True, ""


def abort_merge(root: Path) -> None:
    git_ok(root, "merge", "--abort")


def finish_merge(root: Path, message: str) -> str:
    git(root, "commit", "--no-verify", "-m", message, env=_identity_env(root))
    return head(root)
