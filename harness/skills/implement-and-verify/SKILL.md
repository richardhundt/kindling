---
name: implement-and-verify
description: Apply edits surgically from an implementation spec, run targeted pytest checks, and verify the diff.
roles: [Work/worker]
tags: [implementation, testing]
---

# Implement and Verify (Fresh-Context Stage)

Execute the Stage 1 Implementation Spec directly — do not re-explore the whole codebase.

1. Read only the exact line ranges you are about to modify (`shell_read_file(path, start_line=..., end_line=...)`).
2. Apply each change with `shell_edit_file` (or `shell_write_file` for new files), including any required doc/rule updates and tests.
3. Run the targeted test command via `shell_run` (e.g. `pytest -q tests/...`). If a test fails, fix and re-run until green.
4. Run `shell_changes` to confirm the diff is clean and complete, then finish with a brief summary (no tool call).
