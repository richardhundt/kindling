---
name: implement-and-verify
description: Reproduce the issue, implement the minimal verified fix from a specification, and confirm a clean diff.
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

# Implement and Verify (Solution Space)

## Goal
Resolve every acceptance criterion in the problem-space specification with a minimal, clean, well-tested patch verified via the repository's native test runner, leaving a clean scoped diff ready for review.

## Inputs
- `spec` / `parentSpec` (problem statement, acceptance criteria, verified codebase map, verification command).
- `brief`, `priorFix`, `PassNote` dead ends, and any pre-hydrated Silver/Gold `Convention`s.

## Procedure
1. **Inspect target lines:** call `shell_read_file(path, start_line=..., end_line=...)` on the exact ranges from the specification's Codebase Map.
2. **Reproduce first:** run the specification's test command (or a minimal reproducer) via `shell_run` to confirm the baseline failure and environment.
3. **Design and apply the minimal fix:** edit the relevant source files with `shell_edit_file` (or `shell_write_file` for new files), and add/update tests covering every acceptance criterion.
4. **Verify green:** re-run the targeted test command via `shell_run` after your final edit; inspect tracebacks and iterate until all relevant tests pass.
5. **Audit diff and conclude:** call `shell_changes()` to confirm your diff is clean and strictly in scope, then stop calling tools and fill in the Completion Template (or Checkpoint Template if partial work remains near the turn budget).

## Output Templates

### On Success (`Patch`)
```markdown
- **Root cause:** <1–2 sentences>
- **Changes:** `<path>`: <what changed and why>
- **Verification:** `<exact shell_run command>` -> `<pass summary>`
```

### On Partial Progress (`Checkpoint`)
```markdown
- **Completed:** <edits applied and tests currently passing>
- **Remaining:** <exact failing test and root-cause hypothesis>
- **Dead ends ruled out:** <approaches already tested that failed>
```

## Guidelines
- **Verify experimentally:** use `shell_run` early to test hypotheses instead of guessing runtime behavior.
- **Stay strictly in scope:** change only files required by the acceptance criteria and keep existing tests intact.
- **Checkpoint cleanly when stuck:** if tests still fail near the turn budget, emit `Checkpoint` with concrete dead ends so a fresh Pass 2 can converge quickly instead of submitting a broken `Patch`.
