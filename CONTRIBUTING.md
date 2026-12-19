# Contributing to VOCR

VOCR's promise is that work is scoped, reviewed, and promoted only after gates
pass. That applies to contributions too.

- For anything beyond a small fix, open an issue first with goal, scope and
  acceptance criteria (the same shape VOCR asks for).
- Read [`AGENTS.md`](AGENTS.md) (rules for humans and agents alike) and, if you
  touch scope, secret scanning, review or promote,
  [`docs/THREAT_MODEL.md`](docs/THREAT_MODEL.md).

## Dev setup

```powershell
git clone https://github.com/JeansBraindead/Codex-VOCR.git
cd Codex-VOCR
py -3.12 -m venv .venv            # macOS/Linux: python3.12 -m venv .venv
.\.venv\Scripts\Activate.ps1      # macOS/Linux: source .venv/bin/activate
pip install -e .[dev]
python -m pytest -q
```

The tests are developer-only; they create temporary git repos and need a git
identity (`git config --global user.name/user.email`).

## Pull requests

- Keep them small and focused; describe goal, scope and how you verified it.
- Tests must pass on Windows and Linux (CI runs both).
- If you change the skill, update both copies (`src/vocr/skill/SKILL.md` and
  `plugin/vocr/skills/vocr/SKILL.md`); a test checks they are identical.
- Docs on GitHub are in English. If you change user-facing behaviour, a
  command or a setting, update both `README.md` and the German
  `README.de.md` (the settings tables must list the same keys and defaults
  as `Settings` in `src/vocr/config.py`).
- Never weaken a gate silently. Changes to promote, scope or secret handling
  need a sentence in the PR on why they stay safe.
