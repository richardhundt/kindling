---
name: specify
description: Expand a short task brief into a concrete, line-referenced implementation spec (read-only).
roles: [Work/specifier, Work/worker]
tags: [spec, planning]
---

# Specify (Read-Only Stage)

Turn the task brief into an actionable implementation spec for Stage 2. Do not modify files or ask interactive questions — resolve routine details from the repository's own docs, rules, and tests.

1. Locate target code, docs/spec rules, and existing tests with `shell_grep_files` + targeted `shell_read_file` slices (avoid reading long design docs end-to-end).
2. Stop exploring once you know the exact change and output a concise spec with four sections:
   - **Files & lines:** exact paths and line ranges to change.
   - **Code edits:** exact functions, signatures, data flow, and edge cases.
   - **Docs & tests:** any numbered specification rules, doc tables, or test cases that must stay in sync.
   - **Verify:** exact `pytest -q ...` command for Stage 2 to run via `shell_run`.
