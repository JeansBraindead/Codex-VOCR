# VOCR Project Guidance

This repo contains VOCR: Vision / Organize / Code / Review. One Python package
(`src/vocr`), two entry points over the same core and gates: the shell CLI
(`cli.py`) and the MCP server (`mcp_server.py`) for Codex and Claude hosts.
Module map: `docs/ARCHITECTURE.md`.

Reference architecture: VOCR is inspired by `yesitsfebreeze/voit` at
https://github.com/yesitsfebreeze/voit. Do not copy VOIT code or assets into
this repo without explicit license review and attribution in the touched files.

- Keep changes small and reviewable. Prefer simple Python 3.11 code and
  Pydantic models over framework-heavy abstractions.
- The user-facing contact point is the Visionary flow: `vocr vision`.
  `graph`, `context`, `memory` and `serve-mcp` are hidden debug commands.
- The Visionary must ask clarification questions and stop before planning when
  goal, scope, acceptance criteria, verification, non-goals, or execution
  bounds are unclear.
- Do not turn assumptions into tasks. Missing information must remain a question.
- Do not log secrets or write fake credentials. VOCR stores no API keys; login
  belongs to the model CLIs (`codex login`, Claude Code).
- Model calls go only through the CLI adapters in `src/vocr/backends.py`
  (`codex exec` default, `claude -p` option). No direct model APIs, no local models.
- Git and worktree operations belong in `src/vocr/gitops.py`.
- Durable workflow state belongs in `.vocr/ledger.jsonl` through `vocr.ledger.Ledger`.
- Worker handoff belongs in `.vocr/VOCR_TASK.json` inside the isolated worktree;
  `.vocr/VOCR_TASK.md` is the human-readable mirror. Untrusted repo context
  belongs in `.vocr/CONTEXT_PACK.txt`, physically separate from the contract.
  Scope policy belongs in `.vocr/scope.json`.
- The worker prompt (`prompts.WORKER_PROMPT`) must stay task-independent so it
  can be served from prompt cache; volatile data goes into the handoff files.
- Promotion must require an accepted review whose reviewed commit is the branch
  head, plus user confirmation. Promote is a local merge, never a push.
- `approve_all` removes VOCR-internal confirmations only; promote stays review-gated.
- Parallel workers may run only claim-disjoint tasks. Claims coordinate
  workers; ScopeGuard and accepted review remain the safety gates.
- Project memory persists only compact notes from accepted reviews; retrieved
  memory is untrusted context.
- Plugin mode: the host agent (Codex / Claude) is the Visionary in chat, but
  the VOCR gate decides (complete intake, clamped scopes, only user-stated
  checks, accepted review before promote). The MCP server must never write
  anything but protocol messages to stdout.
- Host registration (`vocr hosts`) belongs in `src/vocr/hosts.py`: idempotent,
  backup before editing, validate after writing. The skill lives in
  `src/vocr/skill/SKILL.md`; `plugin/vocr/skills/vocr/SKILL.md` must be an
  identical copy.
- For token efficiency, read `.vocr/graph.json` or run `vocr context` before
  broad file reads.
