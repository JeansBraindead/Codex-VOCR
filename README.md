# VOCR

**English** · [Deutsch](README.de.md)

**Vision / Organize / Code / Review** turns a request into a reviewed, local
merge. VOCR is a process-safe orchestrator for **Codex CLI** (default) and
**Claude Code** workers: it first pins down *what* you want, plans small
tasks, runs each worker sealed off in its own git worktree, checks the result
with hard gates plus an AI review, and merges only what you confirm. It is
token-saving by design: workers get a contract and a ranked slice of your
code instead of searching the whole repo.

<p align="center"><img src="docs/assets/pipeline.svg" alt="VOCR pipeline: Vision, Organize, Code, Review, Promote, with hard gates between Code and Review" width="820"></p>

- One Python CLI, no GUI, no API keys in VOCR (login is handled by the model CLI).
- Two entry points over the same core: the **shell** (`vocr ...`) and a
  **plugin / MCP server** for the Codex app, Codex CLI, Claude Code and Claude Desktop.
- CLI messages are in German.
- Inspired by [VOIT](https://github.com/yesitsfebreeze/voit); an independent
  implementation, no VOIT code copied.

## Why VOCR

Coding agents are fast, but "just let it run" breaks down on real projects:
vague goals become invented requirements, edits leak outside the intended
area, nobody checks whether the tests still pass, and every run re-reads the
repository at your expense. VOCR puts a process around the agent:

- **Clarify before code.** No planning until goal, scope, acceptance criteria,
  verification, non-goals and execution bounds are stated in your words.
  Missing information stays a question, never an assumption.
- **Isolate every worker.** Each task gets its own worktree and branch; workers
  never share a conversation and only see what the orchestrator hands them.
- **Gate, then review.** Scope, secrets and your own checks are enforced
  deterministically; an AI reviewer (by default the *other* provider, if
  installed) has to agree on top.
- **You stay in charge.** Promote is a local `--no-ff` merge of exactly the
  reviewed commit, after your confirmation. VOCR never pushes.

## How it works

1. **Vision**: the Visionary clarifies six points: **goal, scope, acceptance
   criteria, verification, non-goals, execution bounds**.
2. **Organize**: the planner splits the work into small tasks with scope globs
   and dependencies; you see the plan before anything runs.
3. **Code**: workers run in isolated worktrees (claim-disjoint tasks in
   parallel); VOCR commits their changes itself.
4. **Review**: hard gates, then an AI review. Rejected work is retried with
   distilled feedback, up to `max_retries`.
5. **Promote**: accepted tasks are merged locally once you say so.

Task states: `planned → running → accepted | needs_changes | blocked →
promoted | aborted`.

## Install (one command)

Windows (PowerShell):

```powershell
irm https://raw.githubusercontent.com/JeansBraindead/Codex-VOCR/main/install.ps1 | iex
```

macOS / Linux:

```sh
curl -fsSL https://raw.githubusercontent.com/JeansBraindead/Codex-VOCR/main/install.sh | sh
```

The installer checks for Git, installs [uv](https://docs.astral.sh/uv/) if
needed, installs VOCR as a tool (`uv tool install`; Python 3.12 is fetched if
missing), offers to install the Codex CLI and registers VOCR with Codex / Claude
via `vocr hosts install`. Non-interactive: `VOCR_YES=1`. Other branch/tag:
`VOCR_REF=<ref>`. From a checkout: `powershell -ExecutionPolicy Bypass -File .\install.ps1`
or `sh install.sh`.

Then, once: `codex login` (ChatGPT account). For Claude as an option: install
Claude Code and start/sign in to `claude` once.

### Sharing with friends

Requirements on the receiving machine: **Git** and one model CLI, i.e.
**Codex CLI + `codex login`** (default) **or Claude Code** (signed in).
Python is not required; uv brings it along. The same one-liners above work.
The installer is safe to re-run and ends with a summary of what worked and
what is missing.

- Update: `vocr update`
- Uninstall: `vocr hosts remove`, then `uv tool uninstall vocr`

## Quickstart (shell)

```sh
cd my-project
vocr init                         # config, git exclude, repo graph, doctor
vocr vision "Add a --json switch to cli.py"
```

The Visionary asks follow-up questions until the six points are settled, then
plans, shows you the plan and starts the workers after your confirmation.

A structured request needs no model call at all for clarification (English
and German section labels both work, e.g. `Goal:` or `Ziel:`):

```sh
vocr vision "Goal: --json output for status. Scope: src/cli.py, tests/
Acceptance: vocr status --json prints valid JSON.
Verification: python -m pytest -q
Non-goals: no new dependencies. Bounds: until review"
```

| Command | Purpose |
|---|---|
| `vocr vision "..."` | entry point: clarify, plan, run workers up to review |
| `vocr answer "..."` | answer open questions (non-interactive) |
| `vocr run [--retry]` | run (or retry) ready tasks |
| `vocr status` / `show T1` / `diff T1` | state, details incl. review, diff |
| `vocr promote [T1]` | merge accepted tasks locally (with confirmation, no push) |
| `vocr abort T1` / `clean` | discard a task / clean up worktrees |
| `vocr cost [sparsam\|default\|max]` | show / set the cost tier |
| `vocr usage` | token usage per role and task |
| `vocr config [key] [value]` | settings |
| `vocr doctor` | check Git, codex, claude |
| `vocr hosts install/status/remove` | manage the MCP registration with Codex / Claude |
| `vocr update` | update VOCR, refresh host registrations |
| `vocr --version` | show the version |

## Codex app / Claude plugin

After the installer, the VOCR tools are available in the Codex app, Codex CLI,
Claude Code and Claude Desktop (restart the host app). Just say in chat:

> Use VOCR to implement in this repo: ...

The host agent then acts as the Visionary: it clarifies the six points with
you, calls `vocr_vision`, shows the plan, starts `vocr_run` with your consent
(runs in the background), reports progress and calls `vocr_promote` only after
your explicit OK. The VOCR gate decides, not the agent.

Ways to register VOCR:

1. **Recommended:** `vocr hosts install` (the installer does this). It
   registers the absolute path of `vocr`, so it works even if the app sees a
   different `PATH`. Options: `--no-codex`, `--no-claude-code`,
   `--no-claude-desktop`; by default all detected hosts. Every change is
   idempotent and creates a `.vocr-bak` backup first.
2. **Alternative:** as a plugin from this repo (it doubles as a marketplace,
   see [`plugin/vocr/README.md`](plugin/vocr/README.md)), e.g. in Claude Code:
   `/plugin marketplace add JeansBraindead/Codex-VOCR` and
   `/plugin install vocr@vocr`. The plugin needs `vocr` on the `PATH`.

   Use **either** `vocr hosts install` **or** the plugin, not both, otherwise
   the app shows two VOCR servers. On macOS, apps launched from the Dock often
   do not have `~/.local/bin` on their `PATH`: there `vocr hosts install` is
   the safe choice because it registers the absolute path.

MCP tools: `vocr_init`, `vocr_vision`, `vocr_run`, `vocr_status`, `vocr_show`,
`vocr_diff`, `vocr_promote`, `vocr_abort`, `vocr_log`, `vocr_context`
(all take `repo_path`).

## Add to an existing project

- **Shell:** `cd project && vocr init`. If the folder is not a git repo yet,
  VOCR asks (`vocr init --git --commit` skips the question).
- **Plugin:** just use it; VOCR sets itself up in the project on the first
  tool call. Or register it in the project permanently:
  `vocr hosts install --project .` writes `.codex/config.toml`, `.mcp.json`
  (Claude Code), the skills under `.codex/skills` / `.claude/skills` and a
  marked VOCR section in `AGENTS.md`. Remove with `vocr hosts remove --project .`
  Note: these project files contain absolute paths of this machine.

## Gates & safety

A task is only `accepted` if **all** hard gates are green **and** the AI review
agrees:

1. Worker exit code ok and the diff is not empty.
2. Scope: every changed file lies inside the scope globs; `.git`, `.vocr` and
   similar paths are off limits.
3. Secret scan of the diff (plus `gitleaks`, if installed).
4. Checks from your verification (only commands you stated yourself).
5. AI review (reviewer `auto` = the other provider, if installed).

Promote merges locally (`--no-ff`, no push), only with an accepted review whose
reviewed commit is exactly the branch head, and only with your confirmation.
If the base has moved, the checks run again after the merge. Details:
[docs/THREAT_MODEL.md](docs/THREAT_MODEL.md).

## Isolation & knowledge

<p align="center"><img src="docs/assets/isolation.svg" alt="Orchestrator versus sealed roles: worker, reviewer and planner only receive the contract, a graph slice, tools and instructions" width="820"></p>

- **Sealed roles:** workers, planner and reviewer are separate processes with
  no shared conversation, no MCP servers, no web, no Codex memories and no
  entries in your Codex / Claude history (`--ephemeral` or
  `--no-session-persistence`). They only know the contract, the graph slice,
  their tools and their instructions.
- **`vocr config isolation strict`:** the worker runs in a sealed workspace:
  target files in full, dependencies only as signature skeletons. If it needs
  more, it asks for it (`context_requests`) and VOCR loads it deterministically
  (up to `isolation_expand_rounds`). Checks and review run in the full worktree.
- **Self-learning:** VOCR records each model call compactly in
  `.vocr/sessions/` (files read/edited, slice hits, final report). Once the
  folder exceeds `session_cap_mb`, the records of promoted tasks are
  evaluated: files a task really needed become context hints, one cheap model
  call merges new lessons into the project knowledge (add / update / remove),
  knowledge about deleted code is dropped, then the records are deleted.
  Manually: `vocr memory compact`.

<p align="center"><img src="docs/assets/knowledge-loop.svg" alt="Knowledge loop: session records are distilled at the size cap into project knowledge and context hints, which produce better slices" width="820"></p>

- **No bloat:** memory is capped, the ledger compacts finished tasks above
  5 MB, `run.log` rotates, `vocr status` reports leftover worktrees.
  `vocr usage` shows the slice hit rate.

## Cost tiers

`vocr cost sparsam|default|max`: the orchestrator picks model and reasoning
effort per role (planner, worker, reviewer):

| Tier | Behaviour |
|---|---|
| `sparsam` (frugal) | cheap planner, mid-tier worker and reviewer; a failed attempt retries one level higher |
| `default` | the CLIs' own defaults (factory setting) |
| `max` | strongest model, highest reasoning effort everywhere |

Your own settings always win: `vocr config worker_model sonnet`,
`vocr config reviewer_effort high`, etc. `vocr cost` and `vocr doctor` show
what is active per role. In the plugin: `vocr_run` with `cost_mode`.

## Token savers

**Where tokens go.** A model call does not read a task once: every round trip
(read a file, run a tool, think, answer) sends the whole conversation again.
So the bill is roughly *what a role has to read × how many round trips it
needs × how many calls there are*. VOCR pushes on all three factors - and
never by skipping a check.

### The graph, slices and globs - in plain words

Imagine giving a new colleague a 60-file project and one small job. You would
not hand them the whole folder; you would say "these two files are yours, and
these three are the ones they talk to." That sentence is the **graph slice**.
VOCR writes it automatically, in four steps:

<p align="center"><img src="docs/assets/graph-method.svg" alt="Four steps: map the repo as dots and lines, light up the task's files, let importance flow along the lines, cut the top files into a slice - about 1,000 tokens instead of 126,000" width="820"></p>

1. **Map the repo once.** Every file is a dot. A line means "this file uses
   that one" (imports and calls). The map is stored in `.vocr/graph.json`;
   afterwards only files whose content changed are read again.
2. **Light up the task.** The files named in the task's scope are pinned.
   Files that share the task's words light up too (word ranking, BM25).
3. **Let importance flow.** Light spreads along the lines (personalized
   PageRank): what the target files use glows brightly, what uses them glows
   a little, far-away files stay dark. Hub files cannot outshine the target.
4. **Cut the slice.** The top files are kept: target files with their
   relevant code lines (line numbers included), neighbours with one summary
   line each. On VOCR's own repo that is about **1,000 tokens instead of about
   126,000**. The slice is a map, not a cage: the worker can still open (in
   strict mode: request) any file it needs, and VOCR logs how often that
   happens to make the next slices better.

**Globs** are the fence around a task:

<p align="center"><img src="docs/assets/scope-globs.svg" alt="A scope is a fence of path patterns: files inside may change, the scope gate rejects changes outside; a narrow fence is pinned into the slice" width="820"></p>

- A glob is a path pattern: `src/vocr/ledger.py` is one file, `src/**` is
  everything below `src/`, `*.md` every Markdown file at the top level.
- The worker may change only files inside the fence. After it is done, the
  scope gate checks every changed file, renames included.
- A narrow fence (up to 20 files) is pinned into the slice, so the worker
  starts at the right file instead of searching for it. Planner and Visionary
  may narrow the scope you gave, never widen it.
- Fences also decide parallelism: overlapping tasks never run at the same time.

Glossary: **graph** = the map of files and who uses whom · **slice** = the
small, task-specific cut of that map · **glob** = a path pattern ·
**seed** = a file the task points at directly · **PageRank** = "importance
flows along the lines", the idea behind early web search.

### Data, not prose

Roles never talk to each other in sentences. Every hand-off is a small typed
record that VOCR validates before anyone acts on it:

<p align="center"><img src="docs/assets/data-not-prose.svg" alt="Four records travel between the roles: task contract, worker result, review and ledger event - validated, fields decide, append-only" width="820"></p>

- **Contract** (`.vocr/VOCR_TASK.json`): task id, goal, scope globs,
  acceptance criteria, the checks you typed, non-goals, retry feedback.
- **Worker result** (the `VOCR_RESULT {...}` line): `done`, `needs_info` or
  `blocked`, plus open questions and files it needs.
- **Review** (JSON schema enforced by the CLI): `accepted`,
  `needs_changes` or `blocked`, findings with severity, path and line, and
  the exact commit that was reviewed.
- **Ledger** (`.vocr/ledger.jsonl`): one event per line, append-only. The
  current state is a replay of it, so a crash loses nothing.

Why this saves tokens *and* errors: no greetings or repetition to pay for;
a wrong shape is rejected instead of half-understood; decisions read fields,
never sentences (promote needs `decision = accepted` **and** the reviewed
commit = branch head); the fixed worker prompt stays byte-identical for the
cache. Free text only lives inside short fields such as `summary`; humans
get a Markdown mirror (`VOCR_TASK.md`).

### Compiling knowledge: smarter, not bigger

VOCR learns from every promoted task, but it compiles what it learns instead
of hoarding it - like a good engineer who keeps a short notebook, not a copy
of every chat:

<p align="center"><img src="docs/assets/knowledge-compile.svg" alt="Measured: 13 protocols with 26 KB compiled into 5.7 KB of project knowledge with hard caps; each call reads at most 3 notes" width="820"></p>

- Every model call leaves a compact protocol (files read and edited, reads
  outside the slice, findings, turns, tokens) in `.vocr/sessions/`.
- When that folder passes `session_cap_mb`, VOCR compiles it: the files a
  task really needed become **file hints** that sharpen future slices, and
  one cheap model call compares the new lessons with what is already known -
  add, refine or remove, newer wins. Then the protocols are deleted.
- Measured on the benchmark repo: 13 protocols (26 KB) → 5 file hints,
  1 new note, 2 refined notes; 10 protocols deleted; project knowledge
  5.7 KB.
- **It cannot bloat what a role reads:** each call gets at most 3 notes
  (≈ 600 tokens), ranked against its task - no matter how much is stored.
- **It cannot bloat the disk:** same lesson = same ID (no duplicates);
  notes about files that no longer exist are dropped; hard caps of 150 notes
  and 300 file hints push the oldest out; the ledger is compacted above
  5 MB and `run.log` rotates at 1 MB.
- Only promoted tasks teach; aborted or stale protocols are deleted
  unread. Knowledge is untrusted context: it guides slices and briefs, it
  never overrides a contract or a gate.

### All token savers

**Less to read**
- Graph slice instead of repo search (see above); in `isolation strict` the
  worker gets the target files in full and every other file only as
  signatures.
- Workers, planner and reviewer start sealed: no MCP servers (not even VOCR
  itself), no web search, no CLI memories, no session history, only the tools
  they need.
- Incremental knowledge: reviewed work is settled. Retry workers get only the
  findings and the affected files; on re-review the reviewer sees only its
  open findings and the delta. Before an incremental "accepted" counts, a
  full final review runs.
- Retries get only distilled error output, not full logs.
- Project knowledge from accepted reviews, distilled and capped, so it never
  grows into a second repo.

**Cheaper calls**
- The worker prompt is byte-identical for every task and retry, so it is
  served from the prompt cache; contract and slice are appended after it
  (`prompt_mode inline`). The files in the worktree stay the source of truth
  (`.vocr/VOCR_TASK.json`, `VOCR_TASK.md`, `CONTEXT_PACK.txt`, `scope.json`).
- Cost tiers pick smaller models and lower effort where they suffice
  (`cost_mode sparsam`).

**Fewer calls and round trips**
- Structured requests (`Goal: ... Scope: ...`) skip the clarification calls;
  a `Tasks:` section even skips the planner.
- Planner and reviewer answer in a CLI-enforced JSON schema - no "please
  answer in JSON" retries.
- Baseline checks run once per base commit, not per task.
- Claim-disjoint tasks run in parallel.
- Retries stop when a task burns more than `token_budget_factor` × the median
  worker tokens.

## Benchmark

Does strict isolation pay off? Measured, not assumed.

<p align="center"><img src="docs/assets/benchmark.svg" alt="Strict vs normal isolation, normal = 100: worker input 81, turns 77, wall time 77, uncached input 128, cost-weighted input 109" width="820"></p>

Setup: VOCR's own code base, seven small real tasks (add a function, count
events, filter tokens, redact a new token type, extend the secret scan, ...),
Claude Haiku as worker and reviewer, one retry, one run per mode. Compared are
the five tasks both modes accepted on the first try.

| | normal | strict | |
|---|---:|---:|---:|
| Worker input tokens | 477,244 | 386,977 | −19% |
| of which uncached | 76,450 | 98,079 | +28% |
| Model round trips | 35 | 27 | −23% |
| Wall time | 184 s | 142 s | −23% |
| Accepted on first try | 5/5 | 5/5 | |
| Reads outside the slice | 1 | 0 | |

**Reading:** strict mode gives the worker less to read and fewer turns, at the
same quality. But every sealed workspace is new, so less of the prompt is
served from cache; weighted by cache price, strict costs about 9% more.
That is why `normal` stays the default: choose `strict` when context size or
speed matters more than cost. One run on a small sample - treat the numbers
as a direction, not a guarantee.

The benchmark also found three bugs that are fixed in this release:
slices could miss the task's own target file, a worker without shell access
reported "blocked" for work VOCR verifies itself, and the secret gate gave a
worker no way to write a test token.

## Settings

`vocr config <key> <value>` writes `.vocr/config.json`; per shell,
`VOCR_<KEY>` overrides it (e.g. `VOCR_WORKERS=2`).

| Key | Default | Meaning |
|---|---|---|
| `provider` | `codex` | planner + worker: `codex` or `claude` |
| `reviewer` | `auto` | `auto` (other provider, if installed), `codex`, `claude` |
| `workers` | `0` | parallel workers, 0 = auto (max. 3) |
| `max_retries` | `2` | automatic rework rounds per task |
| `timeout` | `3600` | seconds per worker run |
| `check_timeout` | `600` | seconds per check command |
| `sandbox` | `workspace-write` | Codex sandbox; `danger-full-access` only deliberately |
| `approve_all` | `false` | skip VOCR-internal confirmations (promote stays review-gated) |
| `baseline_checks` | `true` | run the checks on the base first (detect pre-existing failures) |
| `project_memory` | `true` | use notes from accepted reviews |
| `context_files` | `12` | files in the context pack |
| `context_span_tokens` | `900` | budget for embedded code lines |
| `codex_command` / `claude_command` | empty | explicit path to the CLI (otherwise `PATH`) |
| `codex_model` / `claude_model` | empty | model for that CLI (otherwise its default) |
| `claude_allow_bash` | `false` | allow Claude workers to use Bash |
| `prompt_mode` | `inline` | `inline`: contract + graph slice after the cached worker prompt (saves turns); `files`: the worker reads the handoff files itself |
| `cost_mode` | `default` | cost tier `sparsam` / `default` / `max` (see above) |
| `planner_model` / `worker_model` / `reviewer_model` | empty | model per role (empty = chosen by cost tier) |
| `planner_effort` / `worker_effort` / `reviewer_effort` | empty | reasoning effort per role (`low`/`medium`/`high`/`xhigh`/`max`) |
| `token_budget_factor` | `4.0` | stop retries when a task uses more than factor × median tokens (`0` = off) |
| `isolation` | `normal` | `strict`: worker in a sealed stub workspace (see above) |
| `isolation_expand_rounds` | `3` | rounds for loading requested context |
| `session_cap_mb` | `20` | above this size, `.vocr/sessions` is distilled and deleted |
| `load_project_docs` | `true` | load project conventions (AGENTS.md/CLAUDE.md); `false` starts Claude roles with `--setting-sources ""` (currently affects Claude only) |

## Troubleshooting

- **`vocr` not found:** open a new terminal (the installer extended `PATH` via
  `uv tool update-shell`) or add `uv tool dir --bin` to your `PATH`.
- **`codex` not found / VOCR cannot find the CLI:** `npm i -g @openai/codex`;
  or set the path: `vocr config codex_command "C:\path\to\codex.cmd"`.
  Python does not need to be on the `PATH`; uv brings it along.
- **Codex not signed in:** `codex login` (ChatGPT account).
- **Plugin tools missing in the app:** `vocr hosts status`, then
  `vocr hosts install` and restart the app.
- **Background run (plugin):** log in `.vocr/run.log`, in the shell
  `vocr status`. The next `vocr run` cleans up aborted runs.
- **No git repo / no commit:** `vocr init --git --commit`.

More: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md),
[docs/THREAT_MODEL.md](docs/THREAT_MODEL.md), [CONTRIBUTING.md](CONTRIBUTING.md),
German README: [README.de.md](README.de.md).

License: MIT.
