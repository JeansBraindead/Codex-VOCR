"""Preview all VOCR terminal UI elements (zero model tokens, no side effects).

    .venv/Scripts/python scripts/ui_demo.py            # fancy (in a terminal)
    VOCR_PLAIN=1 .venv/Scripts/python scripts/ui_demo.py   # plain text
    .venv/Scripts/python scripts/ui_demo.py | cat      # piped -> plain text
"""

from __future__ import annotations

import random
import sys
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from vocr import ui  # noqa: E402


def main() -> None:
    ui.banner()
    ui.banner(compact=True)
    ui.rule("Demo")

    ui.phase("vision")
    ui.box(
        "Vision",
        [
            "Ziel: Login-Seite mit Passwort-Reset",
            "Scope: src/auth/*, templates/login.html",
            "Akzeptanz: pytest tests/auth gruen, Reset-Mail wird versendet",
            "Nicht-Ziele: OAuth, 2FA",
            "Eine sehr lange Zeile, die auf schmalen Terminals sauber abgeschnitten werden muss, statt umzubrechen.",
        ],
    )

    ui.phase("organize")
    plan = [
        ("T1", "planned", "Passwort-Reset-Token Modell + Migration"),
        ("T2", "planned", "Reset-Mail versenden"),
        ("T3", "planned", "Login-Template ueberarbeiten"),
    ]
    ui.task_table(plan)

    ui.phase("code")
    with ui.spinner("Worker laufen (3 parallel)") as spin:
        def worker(task_id: str) -> None:
            for step in ("Worktree bereit", "codet", "Gates gruen"):
                time.sleep(random.uniform(0.3, 0.9))
                spin.print(f"  [{task_id}] {step}", color="bright_black" if step != "Gates gruen" else "green")

        threads = [threading.Thread(target=worker, args=(t,)) for t, _, _ in plan]
        for thread in threads:
            thread.start()
        time.sleep(1.0)
        spin.update("Worker laufen, warte auf Gates")
        for thread in threads:
            thread.join()
        time.sleep(0.3)

    ui.phase("review")
    with ui.spinner("AI-Review", persist=False):
        time.sleep(0.6)
    ui.task_table(
        [
            ("T1", "accepted", "Passwort-Reset-Token Modell + Migration"),
            ("T2", "needs_changes", "Reset-Mail versenden"),
            ("T3", "blocked", "Login-Template ueberarbeiten - Scope verletzt: src/other.py"),
            ("T4", "running", "Nachbesserung T2"),
            ("T5", "aborted", "Verworfen"),
            ("T6", "promoted", "Bereits gemergt"),
        ]
    )
    ui.rule()
    ui.celebrate("T1 promoted -> main")


if __name__ == "__main__":
    main()
