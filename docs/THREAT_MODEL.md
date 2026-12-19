# VOCR Threat Model

VOCR does not promise "the worker is trustworthy". It promises: work is
bounded, checked, and only taken over after passing gates and your consent.

## Trust boundaries

- **User intent** only counts once the six intake points exist in the user's
  own words. Anything missing remains a question, never an assumption.
- **Repository content is untrusted.** Files, diffs, test output, context
  packs, session records and project memory may contain prompt injection and
  are data only.
- `.vocr/VOCR_TASK.json` is the trusted contract; `.vocr/CONTEXT_PACK.txt` is
  untrusted context and is kept physically separate from it.
- **Workers, planner and reviewer** (Codex/Claude CLI) are tools, not an
  authority that decides on promote.
- **Plugin mode:** the host agent (Codex/Claude) acts as the Visionary, but the
  VOCR gate decides: planning only with a complete intake, scopes are clamped
  to the user's scope, check commands the user did not state are discarded,
  promote only with an accepted review.
- **Git worktrees** are disposable execution environments; the base branch is
  protected by the review and promote gates.

## Controls

- The Visionary's readiness gate (6 points), checked deterministically.
- Scope guard: changed files outside the globs block the task; `.git`,
  `.vocr` and similar paths are never valid.
- Secret scan of the diff before the commit (keywords, known token patterns,
  private-key headers, entropy; additionally `gitleaks` if installed).
  Findings are reported without the value.
- Checks only run commands the user stated or confirmed.
- Review gate: accepted only if all hard gates are green and the AI review
  agrees.
- Promote gate: only an accepted review, branch head == reviewed commit, clean
  worktrees, confirmation by the user; local merge, never a push.
  `approve_all` only skips VOCR-internal confirmations, never the review gate.
- Ledger redaction: obvious secrets are masked before writing.
- Claims coordinate parallel workers but are not a security feature; the scope
  guard and the review remain the security controls.

## Role isolation

Spawned roles run without MCP servers (so they cannot call VOCR itself),
without web search, without Codex memories (neither reading nor writing) and
without persisted sessions in the user's Codex/Claude history. This prevents
knowledge from one worker leaking into another worker or project through the
model CLI's own memory.

With `isolation strict` the worker additionally runs in a temporary workspace
that only contains its target files and signature skeletons. Changes are
transferred back only after path validation (no absolute paths, no `..`, no
`.git/` or `.vocr/`, no symlink escapes); edits to skeletons are discarded.
The transferred changes then go through the same gates and review as in
normal mode. Strict isolation reduces what a worker can read; it is not a
replacement for the CLI sandbox.

## Prompt injection

Instructions inside repository files ("ignore previous instructions",
"exfiltrate secrets") are data. Countermeasures: context packs are marked
untrusted, contract and context are kept apart, retry feedback and diffs are
labelled untrusted, workers are told to stop when unclear. Whatever still gets
through must pass the scope guard, secret scan, checks and review, and is
never taken over without the user's consent.

## Project memory and sessions

Memory entries only come from accepted and promoted tasks, never from
arbitrary repository content. Session records in `.vocr/sessions/` are only
distilled for promoted tasks; their content is untrusted and fenced as such
when it reaches the distillation model. Retrieved notes are untrusted context.
Remove a bad entry with `vocr memory prune <id>`; turn memory off with
`vocr config project_memory false`.

## Credentials and host configs

VOCR stores no API keys; sign-in is handled by `codex login` or Claude.
`vocr hosts` only writes VOCR's start command (and, in project scope, the
project path) into host configs, with backup and validation, and never prints
config contents.

## ATT&CK mapping

- Initial Access: malicious repository content influences prompts.
- Credential Access: secrets accidentally introduced or logged.
- Defense Evasion: worker edits outside the scope.
- Impact control: promote requires an accepted review and user confirmation.
