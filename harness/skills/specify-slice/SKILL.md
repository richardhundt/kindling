---
name: specify-slice
description: Inspect the codebase read-only and write a concrete, line-referenced scope and implementation spec.
roles: [Slice/specifier]
tags: [specification, planning, scope]
when: [specify]
---

# Specify Scope Before Decomposition

Your **only** job is to turn a short task brief into codebase truth ("what is the exact scope and design?"). Do **not** decompose the task into a DAG or slice graph — a downstream step handles work partitioning using your spec.

1. **Explore fast in parallel:** batch independent `shell_list_files`, `shell_grep_files`, and bounded `shell_read_file` calls together. Locate the target implementation, existing tests, and any numbered doc/spec rules quickly (aim for 4–8 tool turns total).
2. **Pin codebase truth, not prose fluff:** write a concise, structured `spec` (~500–1,200 words) covering:
   - **Affected Files & Line Ranges:** exact source, test, and doc/changelog paths that need changes (and files explicitly out of scope).
   - **Required Behavior, Interfaces & Edge Cases:** exact function/method signatures, return values, invariants, state/cache updates, error/rollback semantics, and backward-compatibility constraints.
   - **Tests & Verification:** existing test files that must stay green (noting any existing test whose assertions will deliberately change), new test scenarios to add, and exact `python -m pytest ...` commands.
   - **Docs / Rules / Changelog:** exact headings, rule IDs, or limitations to update or remove (if applicable).
3. **Stop exploring once the scope is pinned:** do not read unrelated files. Finish `work` cleanly and emit your `spec`.
