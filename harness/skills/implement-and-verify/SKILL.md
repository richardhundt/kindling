---
name: implement-and-verify
description: Reproduce, implement, verify with repo-native tests, and inspect the diff step by step.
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

# Procedure

Follow these five steps in order using the `spec` and codebase map from your turn record:

1. **Read target lines:** call `shell_read_file(path, start_line=..., end_line=...)` on the exact ranges listed in the spec.
2. **Reproduce first:** run the verification command from the spec via `shell_run` (or a small reproducer test) to confirm the failure and test setup.
3. **Edit surgically:** apply the minimal fix and add/update tests using `shell_edit_file` (or `shell_write_file` for new files).
4. **Verify green:** re-run the targeted test command via `shell_run` until all relevant tests pass.
5. **Inspect diff & conclude:** call `shell_changes()` to verify your diff is clean and scoped, then finish with no tool call using the template below.
   - If tests still fail as you approach the turn limit, choose `Checkpoint` and fill in the **Checkpoint Template** so Pass 2 continues from a fresh context.

# Completion Template (`Patch`)
- **Root cause:** <1–2 sentences>
- **Files changed:** `<path>`: <what changed>
- **Verification:** `<exact shell_run command>` -> `<result>`

# Checkpoint Template (`Checkpoint`)
- **Completed:** <edits and passing tests so far>
- **Remaining:** <exact failing test and traceback summary>
- **Dead ends ruled out:** <approaches already tested that failed>
