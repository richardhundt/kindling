---
name: implement-and-verify
description: Ground directly in the codebase and test runner, apply the minimal verified fix, and submit a clean diff.
roles: [Work/worker, Slice/worker]
tags: [implementation, testing]
when: [leaf]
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
2. **Reproduce early:** run the affected test module(s) and a minimal reproducer via `shell_run` to establish ground truth.
3. **Edit minimally:** apply clean changes with `shell_edit_file` / `shell_write_file` across all affected paths and add targeted tests covering the fix and edge cases. Preserve existing regression tests unless `brief` explicitly changes that behavior.
4. **Verify green & audit diff:** re-run the full affected test module(s) with `shell_run`, inspect `shell_changes()`, and stop calling tools.

## Optional Fractal Pull (`Delegate`)
Use `Delegate` **only** when task scale genuinely benefits from parallel fresh-context children (e.g. multiple independent subsystems or broad parallel exploration):
- `mode: "scout"` — read-only fact gathering (returns cited `file:line` findings).
- `mode: "builder"` — isolated child branch/commit from your WIP (returns `commit` SHA + check status to inspect/cherry-pick/merge).
Do **not** delegate localized 1–3 file fixes; solve them directly.

## Summary Format
- **Root cause:** 1–2 sentences.
- **Changes:** `<path>`: what changed and why.
- **Verification:** `<exact shell_run command>` -> `<result>`.
