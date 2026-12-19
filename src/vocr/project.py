"""Adding VOCR to a project, also an existing one, later on.

Used by `vocr init` (CLI) and `vocr_init` / first tool call (plugin).
Never commits user files silently: an initial commit is only made when
asked for, and refused when secret-looking files would be included.
"""

from __future__ import annotations

import subprocess
from pathlib import Path

from vocr import context, gitops
from vocr.config import Paths, Settings, VocrError, load_settings, write_settings
from vocr.ctx import Ctx
from vocr.ledger import Ledger

SECRET_NAMES = (".env", "id_rsa", "id_ed25519", "credentials.json")
SECRET_SUFFIXES = (".pem", ".key", ".pfx", ".p12")


def is_git_repo(folder: Path) -> bool:
    try:
        result = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=folder, capture_output=True, check=False)
    except OSError as exc:
        raise VocrError("Git ist nicht installiert oder nicht im PATH.") from exc
    return result.returncode == 0


def secret_candidates(root: Path) -> list[str]:
    """Files an initial `git add -A` would include that look like secrets."""
    out = gitops.git(root, "ls-files", "--others", "--exclude-standard")
    hits = []
    for rel in out.splitlines():
        name = rel.rsplit("/", 1)[-1].lower()
        env_variant = name.startswith(".env.") and not name.endswith((".example", ".sample", ".template"))
        if name in SECRET_NAMES or env_variant or name.endswith(SECRET_SUFFIXES):
            hits.append(rel)
    return hits


def init_project(folder: Path, *, provider: str | None = None, create_git: bool = False, initial_commit: bool = False) -> tuple[Ctx, list[str]]:
    """Idempotent. Returns the ctx and human-readable notes about what was done."""
    folder = folder.resolve()
    if not folder.is_dir():
        raise VocrError(f"Ordner existiert nicht: {folder}")
    notes: list[str] = []
    if not is_git_repo(folder):
        if not create_git:
            raise VocrError(f"{folder} ist kein Git-Repository. Mit `vocr init --git` legt VOCR eins an.")
        gitops.git(folder, "init", "-q")
        notes.append("Git-Repository angelegt.")
    root = Path(gitops.git(folder, "rev-parse", "--show-toplevel")).resolve()
    paths = Paths(root)

    if not gitops.has_commits(root):
        if not initial_commit:
            raise VocrError(
                "Das Repo hat noch keinen Commit. Committe deinen Ausgangsstand "
                "(oder `vocr init --git --commit`), damit Worker eine saubere Basis haben."
            )
        secrets = secret_candidates(root)
        if secrets:
            raise VocrError(
                "Erster Commit verweigert, moegliche Secrets wuerden eingecheckt: "
                + ", ".join(secrets[:10])
                + ". Trage sie in .gitignore ein und versuche es erneut."
            )
        gitops.ensure_vocr_excluded(root)
        gitops.git(root, "add", "-A")
        gitops.git(root, "commit", "-q", "--allow-empty", "-m", "Ausgangsstand (vocr init)", env=gitops._identity_env(root))
        notes.append("Erster Commit mit dem aktuellen Stand erstellt.")

    gitops.ensure_vocr_excluded(root)
    if not paths.config.exists():
        # Defaults only: temporary VOCR_* env overrides must never become permanent.
        settings = Settings(provider=provider) if provider else Settings()
        write_settings(paths, settings)
        notes.append(f"Config angelegt: {paths.config}")
    graph = context.refresh_graph(paths)
    notes.append(f"Repo-Graph: {len(graph.nodes)} Dateien indexiert.")
    return Ctx(paths=paths, settings=load_settings(paths), ledger=Ledger(paths.ledger)), notes


def ensure_ready(ctx: Ctx) -> None:
    """Cheap self-initialization for plugin calls on an already-git project."""
    gitops.ensure_vocr_excluded(ctx.paths.root)
    if not ctx.paths.config.exists():
        write_settings(ctx.paths, Settings())
