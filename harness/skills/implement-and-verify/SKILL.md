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
- `spec` / `parentSpec` (problem statement, acceptance criteria, invariants) and `dossier` (Solution-Space Dossier from `Work/explorer`: affected files, repo-wide siblings, neighbouring conventions, full test inventory, and protected assertions).
- `brief`, `priorFix`, `PassNote` dead ends, and any pre-hydrated Silver/Gold `Convention`s.

## Procedure
1. **Explore solution space before designing edits:**
   - Call `shell_read_file(path, start_line=..., end_line=...)` around the target symbols from the specification's Codebase Map.
   - **Sweep siblings & parallel implementations repo-wide:** call `shell_grep_files` across the repository for other classes, subclasses, or managers implementing the same method or interface so parallel code paths in sibling modules are never missed.
   - **Check neighbouring conventions & invariants:** inspect surrounding functions, sibling error/return patterns, side-effects (e.g. cache/header/session/state updates), and related test files (`shell_list_files` on the test directory) so your design matches repository conventions and preserves existing invariants.
2. **Reproduce & verify baseline:** run the **full** affected test module(s) plus a minimal failing reproducer via `shell_run` to confirm the baseline failure and verify existing tests pass before editing.
3. **Design and apply the complete minimal fix:** edit all affected source files (including any sibling implementations found in Step 1) with `shell_edit_file` (or `shell_write_file` for new files), and add/update tests covering every acceptance criterion and boundary case.
4. **Verify full affected suite green:** re-run the entire affected test module(s) (all test files in the area, not just a single test method) via `shell_run` after your final edit; inspect tracebacks and iterate until green.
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

## Decide Locally vs. Escalate (`Explore`)
When `Explore` is enabled (at most once per pass, before `Patch`/`Checkpoint`):
- **Decide locally (do NOT escalate)** when the file path is already in `dossier`, a single quick `shell_read_file` answers your question, or a failing test traceback clearly points to a typo/logic bug in your own edit.
- **Escalate via `Explore(exploreQuery=...)` to `Work/explorer`** when you encounter:
  - an unexpected caller, subclass, or sibling module outside your current `dossier`,
  - an unfamiliar repository-wide convention/sentinel/mapping rule you need verified across sibling files, or
  - a surprise regression in another test module whose root cause requires repo-wide tracing.
- Write a **concrete `exploreQuery`** naming the exact symbol, error message, or hypothesis to investigate. Your working context and any edits already written to disk are preserved automatically and restored when `Work/explorer` replies via `Explored`.

## Guidelines
- **Trust and extend the dossier:** implement across ALL affected files and sibling implementations listed in `dossier` (and any `exploreFindings`), and never weaken protected existing regression tests.
- **Verify experimentally:** use `shell_run` early to test hypotheses and run the full affected test suite to catch regressions.
- **Stay strictly in scope:** change only files required by the acceptance criteria and keep existing tests intact.
- **Checkpoint cleanly when stuck:** if tests still fail near the turn budget, emit `Checkpoint` (or `CheckpointAfterExplore`) with concrete dead ends so a fresh Pass 2 can converge quickly instead of submitting a broken `Patch`.
