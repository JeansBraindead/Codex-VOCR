# VOCR Architecture

One Python package (`src/vocr`), two entry points over the same core and the
same gates: the shell CLI (`cli.py`) and the MCP server (`mcp_server.py`) for
the Codex app/CLI and Claude Code/Desktop.

<p align="center"><img src="assets/pipeline.svg" alt="VOCR pipeline: Vision, Organize, Code, Review, Promote, with hard gates between Code and Review" width="820"></p>

## Modules

| Module | Responsibility |
|---|---|
| `models.py` | Pydantic models: Intake (6 points), Vision, Task, TaskContract, Review, Usage |
| `config.py` | repo root, `Paths`, `Settings` from `.vocr/config.json` + `VOCR_<KEY>` |
| `ledger.py` | `Ledger`: append-only `.vocr/ledger.jsonl`, task state by replay, redaction, lock file, compaction of finished tasks above 5 MB |
| `backends.py` | adapter boundary to the model CLIs: `codex exec` (default), `claude -p`; write/read mode; sealed-role flags; per-role model/effort by cost tier; usage parsing |
| `gitops.py` | all git/worktree operations; VOCR commits the worker's changes itself |
| `guards.py` | deterministic gates: scope globs, claims/waves, secret scan (+ gitleaks) |
| `context.py` | context compiler: repo graph `.vocr/graph.json` (imports, definitions, references), BM25 seeds + personalized PageRank, symbol spans, graph slices (untrusted), symbol expansion for context requests |
| `stubs.py` | strict isolation: signature skeletons, sealed worker workspace with a hash manifest, transfer of changes back into the worktree |
| `sessions.py` | VOCR's own per-call records in `.vocr/sessions/`; above `session_cap_mb`, distillation into project knowledge, then deletion |
| `memory.py` | project memory `.vocr/memory.jsonl`: notes, context hints, merge patches, caps, staleness |
| `visionary.py` | Visionary (clarifying the 6 points) and Organizer (plan); scope clamping, check provenance |
| `runner.py` | Code + Review: worktree, handoff files, worker (normal or strict), gates, AI review, retry, promote, abort, RunLock |
| `prompts.py` | all prompts and answer schemas; task-independent worker prompt |
| `project.py` | add VOCR to (also existing) projects: `vocr init`, `vocr_init` |
| `ctx.py` | `Ctx`: paths + settings + ledger + output function |
| `cli.py` | Typer CLI (messages in German) |
| `mcp_server.py` | MCP over stdio (JSON-RPC); `vocr_run` starts a detached `vocr run` |
| `hosts.py` | `vocr hosts`: MCP registration + skill for Codex, Claude Code, Claude Desktop (user/project) |
| `ui.py` | terminal output (spinner, colors) |
| `skill/SKILL.md` | skill for host agents (copy in `plugin/vocr/skills/vocr/`) |

<p align="center"><img src="assets/graph-method.svg" alt="The graph method in four steps: map, light up, let importance flow, cut the slice" width="820"></p>

How `context.py` picks a worker's context, step by step (plain-language version in the README, section "Token savers").

## Task state machine

```mermaid
stateDiagram-v2
    [*] --> planned
    planned --> running: vocr run
    running --> accepted: gates ok + review accepted
    running --> needs_changes: gate or review rejects (after retries)
    running --> blocked: worker/infra error, aborted run
    needs_changes --> running: vocr run --retry
    blocked --> running: vocr run --retry
    accepted --> promoted: vocr promote (+ confirmation)
    planned --> aborted: vocr abort
    accepted --> aborted
    needs_changes --> aborted
    blocked --> aborted
```

Dependent tasks (`depends_on`) only become ready once their predecessors are
`promoted`.

## Data flow of a task

1. Worktree `<repo>.vocr-worktrees/<task>-<rand>` on branch `vocr/<task>-<rand>` from the base.
2. Handoff inside the worktree: `.vocr/VOCR_TASK.json` (contract, trusted),
   `.vocr/VOCR_TASK.md` (readable mirror), `.vocr/CONTEXT_PACK.txt` (untrusted
   repo context), `.vocr/scope.json` (scope policy).
3. Worker run with the same prompt every time (contract and graph slice are
   appended after it with `prompt_mode inline`); afterwards VOCR commits.
4. Gates: exit code, non-empty diff, scope, secrets, checks.
5. AI review (read-only). Accepted only if gates and review agree; otherwise a
   retry with distilled feedback, up to `max_retries`.

## Sealed roles and strict isolation

<p align="center"><img src="assets/isolation.svg" alt="Orchestrator versus sealed roles: worker, reviewer and planner only receive the contract, a graph slice, tools and instructions" width="820"></p>

Only the orchestrator (runner + ledger) knows the overall state. Every spawned
role is a separate CLI process without a shared conversation:

- **Codex:** `-c mcp_servers={}`, memories off in both directions
  (`memories.use_memories=false`, `memories.generate_memories=false`),
  `web_search="disabled"`, `approval_policy="never"`, `--ephemeral` (no session
  files in `~/.codex`, nothing in the app history) when the installed CLI
  supports it. The sandbox still applies (`workspace-write` or `read-only`).
- **Claude:** `--strict-mcp-config`, `--no-session-persistence`, an explicit
  tool allowlist (no Bash unless `claude_allow_bash`); with
  `load_project_docs false` also `--setting-sources ""`.

With `isolation normal` the worker runs in the full task worktree. With
`isolation strict` (`runner._work_strict`):

1. `context.select_files` ranks files for the task; up to 8 in-scope files
   (plus retry focus files and earlier requests) are copied **byte-exact**,
   the other ranked files only as **signature skeletons** (`stubs.skeleton`:
   imports, signatures, docstrings, short constants; bodies omitted).
2. `stubs.build_stub_workspace` writes them to a temporary directory together
   with a hash manifest; the `.vocr/` handoff files are copied alongside.
3. The worker runs there. `stubs.collect_changes` diffs against the manifest;
   edits to skeletons are never synced back, symlinks are ignored.
   `stubs.apply_changes` validates every path (no absolute paths, no `..`, no
   `.git/`/`.vocr/`, no symlink escapes) before writing into the worktree.
4. If the worker's report lists `context_requests` (or it touched skeletons),
   `context.expand_symbols` resolves them and the round repeats with the extra
   files in full, up to `isolation_expand_rounds`. Each expansion is logged
   as `context_expanded` in the ledger.
5. Gates, checks and review then run in the full worktree, exactly as in
   normal mode.

## Sessions and the knowledge loop

<p align="center"><img src="assets/knowledge-loop.svg" alt="Knowledge loop: session records are distilled at the size cap into project knowledge and context hints, which produce better slices" width="820"></p>

<p align="center"><img src="assets/data-not-prose.svg" alt="Typed hand-off records: contract, worker result, review, ledger event" width="820"></p>

<p align="center"><img src="assets/knowledge-compile.svg" alt="Knowledge compilation with hard caps and four anti-bloat valves" width="820"></p>

- `sessions.record` stores one compact JSON per model call in
  `.vocr/sessions/`: role, backend, exit code, files read/edited (parsed from
  Claude stream-json tool calls or Codex `--json` events), slice files, reads
  outside the slice, the final message (capped at 2000 chars) and usage.
  Recording never fails a run.
- `vocr usage` reports the slice hit rate (share of worker reads that stayed
  inside the slice).
- `sessions.compact` runs when the folder exceeds `session_cap_mb` (or via
  `vocr memory compact`). For **promoted** tasks the files the worker really
  needed become context hints (`memory.add_context`), and one model call
  (planner backend; in cost tier `default` without a `planner_model` it runs
  as `sparsam`) merges fixed review findings and worker reports into the
  existing notes as an add/update/remove patch. Records of aborted, unknown or
  stale (> 30 days) tasks are dropped without learning; records of open tasks
  stay. Notes about files that no longer exist are dropped and memory caps are
  enforced. If the distillation call fails, the affected records are kept for
  a later attempt.
- Session content contains repository text and is treated as untrusted
  wherever it reaches a model.

## Process safety

- **One run per repo:** `RunLock` (`.vocr/run.pid`); a second `vocr run` or
  `vocr_run` is rejected.
- **Crash-safe:** tasks left `running` by a killed process become `blocked` on
  the next run and can be retried.
- **Ledger:** append-only, writes serialized by a thread lock + lock file;
  secrets are masked before writing.
- **Exact review state:** promote requires the branch head to be exactly the
  reviewed commit and the worktree to be clean.
- **Atomic merge:** `merge --no-ff --no-commit`; on conflict or red post-merge
  checks the merge is aborted and the repo stays unchanged.
- **Timeouts:** worker, checks, planner and reviewer have timeouts; on expiry
  the process tree is terminated.
- **MCP:** stdout is exclusively the protocol channel; long runs are detached
  with a log in `.vocr/run.log` (rotated).
- **Host configs:** `vocr hosts` writes idempotently, creates `.vocr-bak`
  backups and restores the original if the result does not parse.
