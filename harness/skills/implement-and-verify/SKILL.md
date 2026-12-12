---
name: implement-and-verify
description: Apply edits surgically from an implementation spec, run targeted verification checks, and verify the diff.
roles: [Work/worker, Slice/worker]
tags: [implementation, testing]
when: [leaf]
verifiers:
  - id: ran-tests-after-edit
    kind: tool_after_edit
    tool: shell_run
    message: "Run targeted tests via `shell_run` after your latest edit to verify your changes before concluding."
  - id: diff-in-scope
    kind: rubric
    question: "Do all modified files stay strictly within the scope of the task brief without removing unrelated functionality?"
---

# Implement and Verify (Fresh-Context Stage)

Execute your specification (`spec` / `parentSpec`) and slice scope (`goal`, `targetFiles`, `contract`) directly — do not re-explore the whole codebase.

1. Read only the exact line ranges you are about to modify (`shell_read_file(path, start_line=..., end_line=...)`).
2. Apply each change with `shell_edit_file` (or `shell_write_file` for new files), including any required doc/rule updates and tests.
3. Run targeted verification commands via `shell_run` using the repo's native test runner (from your spec or `[SANDBOX ENVIRONMENT]`) as soon as your edits are on disk — do not keep exploring first. If a check fails, inspect the traceback, fix, and re-run until green.
4. Run `shell_changes()` (no required arguments; optional `path` to inspect a specific file) to confirm the diff is clean and complete, then finish with a brief summary (no tool call) reporting the exact checks you ran and their results.
5. **Use `Checkpoint` instead of submitting a broken `Patch`:** if you have meaningful partial progress or narrowed down a subtle failure but tests still fail as you approach the turn budget, send `Checkpoint` with what is done, what still fails, and dead ends ruled out so a fresh Pass 2 can finish cleanly.
