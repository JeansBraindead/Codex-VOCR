"""The small bundle of state every command needs."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

import typer

from vocr.config import Paths, Settings, find_repo_root, load_settings
from vocr.ledger import Ledger
from vocr.models import BackendResult


def _echo(message: str = "", *, color: str | None = None, err: bool = False) -> None:
    typer.secho(message, fg=color, err=err)


@dataclass
class Ctx:
    paths: Paths
    settings: Settings
    ledger: Ledger
    echo: Callable[..., None] = field(default=_echo)

    @classmethod
    def load(cls, start: Path | None = None) -> "Ctx":
        paths = Paths(find_repo_root(start))
        return cls(paths=paths, settings=load_settings(paths), ledger=Ledger(paths.ledger))

    def record(
        self, role: str, task_id: str | None = None, *, roots: list[Path] | None = None
    ) -> Callable[[BackendResult], None]:
        """Callback that books token usage of one backend call into the ledger
        and keeps its compact protocol in VOCR's own session store."""
        from vocr import sessions

        def _record(result: BackendResult) -> None:
            self.ledger.record_usage(
                task_id=task_id,
                role=role,
                backend=result.backend,
                usage=result.usage,
                seconds=result.duration_seconds,
            )
            if role != "distill":
                sessions.record(self.paths, task_id=task_id, role=role, result=result, roots=roots or [self.paths.root])

        return _record
