---
name: decompose-dag
description: Decompose a specified task into a thin, contract-pinned, acyclic DAG of child slices.
roles: [Slice/worker]
tags: [planning, decomposition, dag]
when: [root_decompose, recursive]
---

# Decompose into a Contract-Pinned DAG

Your **only** job when decomposing is work partitioning ("how do we carve this into small, verifiable vertical slices?"). Stay strictly read-only and design a clean, minimal DAG (typically 2–4 children):

1. **Trust `parentSpec` when present:** if `parentSpec` is already in your turn record, it is passed automatically to every child slice and to the reducer. Do **not** re-read the codebase from scratch (do at most 1–2 quick line checks if needed), and do **not** copy the entire specification into every child's `contract`! Keep each child's `contract` crisp (3–8 lines): owned files, exact inter-slice interface/seam pins, and which section of `parentSpec` it owns.
2. **If `parentSpec` is empty (recursive sub-split):** explore fast in parallel with batched `shell_grep_files` / `shell_read_file` calls and pin exact interface contracts so siblings agree on signatures and invariants.
3. **Prefer vertical component/feature slices (code + unit tests together):** partition along architectural or subsystem boundaries (e.g. `events`, `runtime`, `wiring`, `reader`, `compiler`, `docs`) so each leaf owns both its implementation file(s) and its matching unit test file(s) and verifies them in a self-contained TDD loop. Only create a separate downstream integration/regression test slice when tests span multiple upstream components (with `dependsOn` listing those components).
4. **Use short local IDs and skip redundant final-verify slices:** name children with short local IDs matching the subsystem or capability (`reader`, `compiler`, `events`, `wiring`, `docs` — no task prefixes or dots). Do **not** add a trailing "verify everything" slice; the coordinator runs the authoritative mechanical check on the fused tree and `Slice/reducer` reviews it automatically once all children finish.
5. **Keep parallel siblings strictly disjoint:** children with no `dependsOn` edge run concurrently in separate git worktrees — keep their `targetFiles` (both source and test files) strictly disjoint so git fusion never conflicts. Order cross-component integration or docs slices that depend on earlier interfaces with `dependsOn`.
