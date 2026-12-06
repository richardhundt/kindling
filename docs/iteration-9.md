# Iteration 9: single-pass Work protocol, configurable passes limit, and shared workshop/MCP settings

## Goal

Replace the unrolled three-pass `Work` charter (`Patch1`/`Sealed1`/`Take1`/`Return1` … `Patch3`/`Drop`) with a single-pass `Work` protocol where **one enactment is one pass** (`passId @key`), while preserving the full **Worker ↔ Reviewer** feedback loop with a configurable `passes` limit in deployment YAML (`workshop.passes`, default `3`).

In the same pass, clean up two open friction items now that Tinderbox supports them:
- **Friction 034 / 035:** Inherit `ContainerNotStarted` from `tinderbox.host.TransientError`, remove `src/kindling/runtime.py` (`FactoryRuntime`), and switch `tinderbox.yml` back to stock `name: runtime`.
- **Friction 033:** Have `Workshop` provide a typed `WorkshopSettings` (or `WorkshopInfo`) Firebox service (`directory`, `docker`, `repositories`) and subclass `tinderbox.mcp.McpTools` as `kindling.shell:ShellMcp` so `KINDLING_WORKSPACES` and `KINDLING_DOCKER` are never duplicated between `workshop` and `shell` entries (and validate `run_limit < timeout` at mount).

## The story

1. Olga (`Work/lead`) assigns task `T-1` from the board. The page submits `Assign` for pass `T-1.p1` (`attempt = 1`, `priorCommit = ""`, `priorFix = ""`).
2. `Workshop` creates the git worktree on `kindling/T-1` and sends `Ready` to `Work/worker` (or `Unavailable` to `lead` if the project has no repository).
3. `worker` edits files and runs commands in its per-ask Docker container (finding `T-1` from `passId = "T-1.p1"` in MCP `_meta`) and sends `Patch`.
4. `Workshop` commits (`Patch 1 of T-1`), runs the project check in a container, and sends `Sealed(commit, check)` to `Work/reviewer`.
5. Rita (`Work/reviewer`) inspects the diff and check output and sends one of:
   - **`Take(taken=commit)`:** `Workshop` merges `--no-ff`, removes the worktree, and sends `Merged(merge, outcome="done")` (or `MergeFailed(reason, outcome="not_done")`).
   - **`Return(fix=...)`:**
     - If `attempt < workshop.passes`: `Workshop` keeps the worktree alive, sends `Returned(outcome="fixes")`, and automatically opens the next pass `T-1.p2` (`attempt = 2`, `priorCommit = commit`, `priorFix = fix`) via `runtime.acting("Work/lead").submit(..., by="workshop")`. The worker receives `priorFix` directly in its next turn on the same branch.
     - If `attempt >= workshop.passes`: `Workshop` removes the worktree and sends `Returned(outcome="not_done")`. No further pass is opened.
   - **`Drop(dropReason=...)`:** `Workshop` removes the worktree immediately and sends `Dropped(outcome="not_done")`.

## Protocol (`protocols/work.charter`)

Single key level (`passId: String @key`) verified `safe: true` (`transfer`) and `completes: proved` (`one enactment`):

- **Bindings:** `passId: String @key`, `taskId: String`, `projectId: String`, `title: String`, `brief: String`, `assignedBy: String`, `attempt: Integer`, `priorCommit: String`, `priorFix: String`, `outcome: "done" | "fixes" | "not_done"`; private branch parameters `workspace`, `reason`, `patch`, `commit`, `check: "passed" | "failed" | "none"`, `taken`, `fix`, `dropReason`, `merge`.
- **Messages (12):** `Assign`, `Ready`, `Unavailable`, `Patch`, `Sealed`, `Take`, `Return`, `Drop`, `Merged`, `MergeFailed`, `Returned`, `Dropped`.
- Compile with `_venv/bin/python -m tinderbox.runtime compile apps/kindling/protocols/work.charter` and check in `protocols/work.protocol.json`.

## Pass ID helper & crash-safe continuation

- Deterministic pass IDs: `pass_id(task, attempt) -> f"{task}.p{attempt}"` and `parse_pass_id(pass_id) -> tuple[str, int]` (splitting on the last `.p`, so dotted task IDs like `P-1.1.p2` parse cleanly to `("P-1.1", 2)`).
- Pass continuation: `Workshop` listens to `DispatchFinished` on `ctx.events`; when `Returned` with `outcome == "fixes"` and `attempt < passes` completes, it submits `Assign` for `pass_id(task, attempt + 1)` via `runtime.acting("Work/lead").submit(tx, by="workshop")` if that pass does not already have a record.
- On startup (`ctx.ready`), `Workshop` scans open workspaces and resumes any pass whose latest `Returned(outcome="fixes")` with `attempt < passes` has no successor pass yet (crash safety).

## Ontology, bridge, config, and UI

- **`ontology.json`:** Replace `patch1`/`fix1`/`patch2`/`fix2`/`patch3`/`fix3` on `Task` with `pass_id`, `attempt` (`integer`), `patch`, `commit`, `check`, `fix`, `merge`, `reason`, `outcome` (`Outcome`: `done`, `fixes`, `not_done`).
- **`tinderbox.yml`:**
  - Switch `runtime` back to stock `name: runtime`.
  - Add `passes: 3` to `workshop` config (`WorkshopConfig.passes: int = Field(default=3, ge=1)`).
  - Update `bridge` facts for the new `Work` messages (`Assign`, `Unavailable`, `Patch`, `Sealed`, `Returned`, `Dropped`, `Merged`, `MergeFailed`).
- **`agent.yml` & `prompts/worker/`:**
  - Switch `shell` entry to `name: kindling.shell:ShellMcp` (remove duplicated `KINDLING_WORKSPACES` and `KINDLING_DOCKER` from `env`).
  - Replace `Patch1`/`Patch2`/`Patch3` instructions with a single `Patch` and `patch` instruction, referencing `priorFix` when non-empty.
- **`ui/`:**
  - Group all passes of a task (`passId` matching `<taskId>.p<n>`) into the task's story view (`story.ts`, `board.ts`, `patch.ts`, `api.ts`).
  - Lead submits `Assign` with `passId = "${taskId}.p1"`, `attempt = 1`, `priorCommit = ""`, `priorFix = ""`.
  - Reviewer sees `Take`, `Return`, and `Drop` on every sealed pass (no `Take1`/`Take2`/`Take3` branching).
  - Board shows open, in-progress (`fixes`), `done`, and `not_done` cleanly.

## What is out

- Agent reviewer (`Work/reviewer` stays `User` in this iteration; Iteration 10 adds the agent reviewer and read-only git review MCP).
- Task triage / classifier and forge integration.

## Done means

- [x] `protocols/work.charter` compiles to `protocols/work.protocol.json` with `safe: true` and `completes: proved` (`one enactment`).
- [x] `src/kindling/runtime.py` is deleted, `ContainerNotStarted` subclasses `tinderbox.host.TransientError`, and `tinderbox.yml` uses stock `name: runtime`.
- [x] `kindling.shell:ShellMcp` reads `directory` and `docker` from `Workshop`'s provided service (friction 033 closed) and refuses `run_limit >= timeout`.
- [x] Configurable `passes` works for `passes: 1`, `passes: 2`, and `passes: 4` (tested end-to-end: Return opens next pass with `priorFix` carried to worker on the same branch; reaching `passes` closes with `outcome="not_done"` and removes worktree; `Drop` closes immediately on any pass).
- [x] Crash-safe pass continuation test: a returned pass (`outcome="fixes"`) whose successor wasn't submitted yet opens the next pass on restart.
- [x] `tests/test_asks.py` still passes (including `ContainerNotStarted` retry/park under stock `ProtocolRuntime`).
- [x] Full Kindling test suite passes, `pyright` is clean on `apps/kindling/src` and `apps/kindling/tests`, and `apps/kindling/ui` builds (`pnpm run build`) cleanly.
- [x] No leftover Docker containers created by this run (note: one pre-existing container `kindling-0d1dd8735c19-work-T-2` from 6 hours prior was left untouched per BRIEF.md).
- [x] Any new friction discovered during the build is recorded in `docs/friction/` (starting at 036); `docs/friction/README.md` marks `033` closed.
