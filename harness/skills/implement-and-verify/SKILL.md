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
3. Run targeted verification commands via `shell_run` using the tools in `[SANDBOX ENVIRONMENT]` (e.g. `pytest`, `ruff`, `mypy`, `pyright`, `cargo test`, `tsc`, `vitest`) as soon as your edits are on disk — do not keep exploring first. If a check fails, fix and re-run until green. In the last few steps of the turn the harness withholds read/grep/list tools while your edits are unverified, so the test run always happens.
4. Run `shell_changes` to confirm the diff is clean and complete, then finish with a brief summary (no tool call) reporting the exact checks you ran and their results.
