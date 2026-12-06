# Iteration 10: Agent Reviewer and read-only Git Review MCP

## Goal

Enable autonomous end-to-end **Worker ↔ Reviewer** passes in Kindling by adding:
1. A read-only Git inspection MCP server (`src/kindling/review.py`, `python -m kindling.review`) over git plumbing against a fixed sealed commit SHA—zero write tools, zero shell/bash, zero containers needed—wired cleanly to `WorkshopInfo` via `kindling.review:ReviewMcp(McpTools[ReviewMcpConfig])`.
2. An agent reviewer patch (`apps/kindling/reviewer-agent.yml`) and prompt templates (`apps/kindling/prompts/reviewer/{instructions,work}.jinja`) that bind an `agent` actor to `Work/reviewer` with the `review` MCP tools and knowledge tools, composable over `tinderbox.yml` + `agent.yml` without breaking human-reviewer deployments.

## The story

1. Olga (`Work/lead`) assigns task `T-1` (`T-1.p1`, `attempt = 1`) on a project with a repository and a check.
2. `Workshop` creates the worktree on `kindling/T-1` and sends `Ready` to `Work/worker`.
3. `worker-agent` edits files and runs commands in its Docker container, then sends `Patch`.
4. `Workshop` commits (`Patch 1 of T-1`), runs the project check in a container, and sends `Sealed(commit, check)` to `Work/reviewer`.
5. `reviewer-agent` receives the `Sealed` turn, inspects the fixed commit via its read-only `review_*` MCP tools (`review_diff`, `review_check`, `review_read_file`, `review_list_files`, `review_grep`, `review_log`)—never touching a working directory—and decides:
   - Pass 1: spots a bug or failed check → sends `Return(fix="...")`.
6. `Workshop` records `Returned(outcome="fixes")` and automatically opens Pass 2 (`T-1.p2`, `attempt = 2`, `priorCommit = commit1`, `priorFix = fix`).
7. `worker-agent` receives `priorFix`, fixes the code in its container, verifies tests pass, and sends `Patch`.
8. `Workshop` commits (`Patch 2 of T-1`), runs the check (`passed`), and sends `Sealed(commit2, "passed")` to `Work/reviewer`.
9. `reviewer-agent` inspects `commit2` via `review_diff` and `review_check`, confirms the fix, and sends `Take(taken=commit2)`.
10. `Workshop` merges `commit2` into the project's branch (`--no-ff`), removes the worktree, and sends `Merged(merge, outcome="done")` to `Work/lead`.

## Read-only Git Review MCP (`src/kindling/review.py`)

- **Plugin (`ReviewMcp(McpTools[ReviewMcpConfig])`):**
  - `needs = (Toolsets, WorkshopInfo)`
  - Overrides `env(ctx)` (using Tinderbox's generic `McpTools[C]` + `env(ctx)` hook) to pass `KINDLING_WORKSPACES=str(ctx.get(WorkshopInfo).directory)` to the stdio server—zero config duplication.
- **Turn routing & strict commit/path confinement:**
  - Reads `passId` from MCP `_meta["tinderbox"]["keys"]`, verifies `protocol == "Work"`, and resolves `task` via `parse_pass_id(pass_id)` and opens `Directory.get(task)` (refusing if no workspace exists yet).
  - Every tool validates `commit`: must match `COMMIT` (`[0-9a-f]{7,64}`) and belong to `workspace.branch` (`git.holds(commit, workspace.branch)`). Any other ref, branch name, flag-like string (`--all`), or commit outside the task branch is refused (`ToolError`).
  - Every path argument is normalized and refused if it is absolute, escapes the repo root (`..`), or targets `.git`.
- **Six read-only tools (prefixed `review` -> `review_*`):**
  1. `diff(commit)` — `git diff <workspace.base> <commit>` (capped at 16,000 bytes with truncation note, matching `shell`).
  2. `list_files(commit, path=".")` — `git ls-tree -r --name-only <commit> [-- <path>]` (capped at 500 entries).
  3. `read_file(commit, path)` — `git show <commit>:<path>` (refusing missing paths cleanly, capped at 32,000 bytes with truncation note).
  4. `grep(commit, pattern, path=".")` — `git grep -n -F -- <pattern> <commit> [-- <path>]` (fixed-string search, capped cleanly; returns `"no matches"` on exit status 1).
  5. `log(commit)` — `git log --oneline <workspace.base>..<commit>`.
  6. `check(commit)` — reads the saved check JSON (`checks/<task>/<commit>.json`) and returns command, result (`passed`/`failed`), status, and output (or `"no check recorded for this commit"` if none ran).
- **Zero write tools, zero shell, zero mutations:** all git operations run via plumbing against the repository's object store, leaving both the repository and any task worktree untouched.

## Prompts & deployment patch

- **`apps/kindling/prompts/reviewer/instructions.jinja`** and **`work.jinja`:** guide the reviewer to inspect `review_diff`, `review_check`, and files at the exact `commit` SHA from `Sealed`, and choose `Take` (copying the exact `commit` into `taken`), `Return` (concrete, actionable `fix`), or `Drop` (only if the task cannot be completed as specified).
- **`apps/kindling/reviewer-agent.yml`:** composable patch over `tinderbox.yml` + `agent.yml`:
  - Adds `review` (`kindling.review:ReviewMcp`, `roles: [Work/reviewer]`, `module: kindling.review`, `prefix: review`).
  - Adds `reviewer-knowledge-tools` (`knowledge-tools`, `roles: [Work/reviewer]`).
  - Adds `reviewer-agent` (`agent`, `role: Work/reviewer`, `prompts: prompts/reviewer`, `limits: {request_limit: 10}`, `attempts: 3`, `settings: {temperature: 0.0, timeout: 120, parallel_tool_calls: false}`).
- **`apps/kindling/model.example.yml`:** add a commented example for `reviewer-agent` so `firebox plan tinderbox.yml --patch agent.yml --patch model.example.yml` stays valid while documenting how to configure a reviewer model.

## Done means

- [x] `src/kindling/review.py` implements all 6 read-only tools + `ReviewMcp(McpTools[ReviewMcpConfig])` using Tinderbox's `McpTools[C]` and `env(ctx)` cleanly with zero workarounds.
- [x] Security & confinement tests (`tests/test_review.py`): refuses commits not on the task's branch, refuses flag-like commit strings, refuses `..` / absolute / `.git` paths, refuses calls outside a `Work` turn, and leaves both the repo and worktree untouched.
- [x] End-to-end autonomous Worker ↔ Agent Reviewer test (`tests/test_review.py`): scripted `worker-agent` (with `ShellMcp` in a real Docker container) and scripted `reviewer-agent` (with `ReviewMcp`) execute a 2-pass loop (`Patch` with bug → check `failed` → `reviewer` inspects `review_check` & `review_diff` → `Return(fix)` → `Workshop` opens Pass 2 with `priorFix` → `worker` fixes bug → check `passed` → `reviewer` inspects `commit2` → `Take` → `Workshop` merges `--no-ff` → `outcome="done"`), plus a pass-budget-exhausted scenario (`passes: 2`, `reviewer` returns twice → `outcome="not_done"` and worktree removed), plus an early `Drop` scenario.
- [x] `firebox plan apps/kindling/tinderbox.yml --patch apps/kindling/agent.yml --patch apps/kindling/reviewer-agent.yml` (with a model patch) resolves cleanly in a test.
- [x] Full Kindling test suite passes, `pyright` is clean on `apps/kindling/src` and `apps/kindling/tests`, and `apps/kindling/ui` still builds cleanly.
- [x] Zero leftover Docker containers created by tests.
- [x] `apps/kindling/README.md` and `apps/kindling/docs/iteration-10.md` updated; any new friction recorded in `docs/friction/` starting at 038.
