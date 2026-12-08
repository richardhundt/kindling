---
name: decompose-dag
description: Decompose a multi-file task into a contract-pinned, acyclic DAG of child slices.
roles: [Slice/worker]
tags: [planning, decomposition, dag]
when: [root_decompose, recursive]
---

# Decompose into a Contract-Pinned DAG

When decomposing a slice into child slices (`Decompose`), stay strictly read-only and design a clean, minimal DAG (typically 2–4 children):

1. **Explore fast in parallel:** batch independent `shell_read_file` and `shell_grep_files` calls together to locate target code, docs/rules, and tests quickly.
2. **Pin exact interface contracts (`contract`):** specify exact function/method signatures, field names, error types, and invariants so parallel siblings never guess incompatible interfaces.
3. **Keep parallel siblings disjoint:** children with no `dependsOn` edge between them run concurrently in separate git worktrees — keep their `targetFiles` strictly disjoint so merges never conflict.
4. **Order dependent stages explicitly (`dependsOn`):** put tests or docs that depend on core code in `dependsOn: ["core"]` (and co-locate any test file whose existing assertions deliberately break under the new behavior, or see rule 5).
5. **Choose `checkCmd` carefully for every child:**
   - Always set a fast, targeted verification command (using `python -m pytest ...` or `python -c ...`) so bugs are caught locally inside the child slice.
   - **Never** set an existing test file that asserts *pre-change* behavior as `checkCmd` on an upstream slice if a *downstream* slice is responsible for updating that test file — otherwise the upstream slice will fail on old assertions and block its downstream test-update slice! Use a targeted smoke/import check upstream and run the full test file on the downstream `tests` slice.
