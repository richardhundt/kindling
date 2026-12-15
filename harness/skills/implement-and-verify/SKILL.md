---
name: implement-and-verify
description: Ground directly in the codebase and test runner, apply the minimal verified fix, and submit a clean diff.
roles: [Work/worker, Slice/worker]
tags: [implementation, testing]
when: [always, leaf]
verifiers:
  - id: ran-tests-after-edit
    kind: tool_after_edit
    tool: shell_run
    message: "Run tests via `shell_run` after your latest edit before concluding."
  - id: diff-in-scope
    kind: rubric
    question: "Do all modified files stay strictly within the scope of the task brief without removing unrelated functionality?"
---

# Implement and Verify

## Goal
Resolve every requirement in `brief` (and `priorFix` if present) with a minimal, verified patch grounded directly in the code and test suite.

## Workflow
1. **Locate & read directly:** grep for symbols and error messages (`shell_grep_files`), read relevant slices (`shell_read_file`), and check parallel sibling implementations/subclasses and existing tests before designing edits.
2. **Parallel teammates mid-work (`send_Delegate`):** when a task spans 3+ modules or requires mapping several subsystems in parallel, call `send_Delegate(delegations=...)` mid-work right alongside your `shell_*` tools:
   - `mode: "scout"` — parallel read-only fact gathering across modules (keeps raw file dumps out of your context; returns cited `file:line` facts).
   - `mode: "builder"` — parallel child branches from your WIP for independent slices or caller updates (returns verified commit SHAs you can `git diff` / `git cherry-pick`). Assign **disjoint `targetFiles`** per sibling builder and include concise Delta slots (`added`, `modified`, `removed`, `unchanged`, `verifyCmd`) so each child knows the exact behavioral delta and protected invariants.
   For localized 1–2 file fixes, skip `send_Delegate` and solve directly.
3. **Reproduce & edit minimally:** run affected tests via `shell_run`, apply clean changes across all affected paths with `shell_edit_file` / `shell_write_file`, and add targeted tests covering the fix and edge cases. Preserve existing regression tests unless `brief` explicitly changes that behavior.
4. **Verify green & audit diff:** re-run the full affected test module(s) with `shell_run`, inspect `shell_changes()`, and stop calling tools.

## Summary Format
- **Root cause:** 1–2 sentences.
- **Changes:** `<path>`: what changed and why.
- **Delta (optional for behavioral/contract changes):**
  - `ADDED:` new behavior or invariant (omit if none)
  - `MODIFIED:` existing behavior changed (`before -> after`)
  - `REMOVED:` removed behavior or `id:<convention_id>` obsolete rule
  - `UNCHANGED:` protected invariants / existing test contracts preserved
- **Verification:** `<exact shell_run command>` -> `<result>`.
