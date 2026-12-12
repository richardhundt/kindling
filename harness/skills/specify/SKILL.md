---
name: specify
description: Expand a task brief into a problem-space specification and factual codebase map (read-only).
roles: [Work/specifier, Work/worker]
tags: [spec, planning]
---

# Specify (Read-Only Problem Space)

Turn the task brief into a clear **Problem-Space Specification & Factual Codebase Map** for Stage 2. Stay strictly in problem space (WHAT must be true) and verified repository facts (WHERE it lives); leave solution design and patch authoring to Stage 2, which has `shell_run` to reproduce and verify experimentally.

1. Locate the relevant modules, symbols, callers, docs/invariants, and existing test suites using `shell_grep_files` and targeted `shell_read_file` slices (avoid reading long docs end-to-end).
2. Stop exploring as soon as the requirements and relevant code locations are clear — do **not** try to mentally design or prove the implementation patch without executing code.
3. Output a concise specification with four sections:
   - **Requirements & Acceptance Criteria:** exact observable behavior required (inputs, outputs, error contracts, edge cases) and invariants/specs that must not regress.
   - **Factual Codebase Map:** exact file paths, line ranges, key functions/classes/callers, and short verbatim anchor lines verified from `shell_read_file`.
   - **Tests & Verification:** existing test files/classes covering this area, new test cases required to prove the fix, and the exact repo-native test command for `shell_run` (e.g. `python tests/runtests.py --settings=test_sqlite --parallel 1 <module>` for Django, `pytest -q <tests>` for pytest repos).
   - **Subtle Interactions to Verify:** non-obvious callers, subclass overrides, or runtime behaviors Stage 2 should test directly via `shell_run`.
