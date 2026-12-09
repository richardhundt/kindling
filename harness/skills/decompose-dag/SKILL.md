---
name: decompose-dag
description: Decompose a specified task into a thin, contract-pinned, acyclic DAG of child slices.
roles: [Slice/worker]
tags: [planning, decomposition, dag]
when: [root_decompose, recursive]
---

# Decompose into a Contract-Pinned DAG

Your **only** job when decomposing is work partitioning ("how do we carve this into small, verifiable slices?"). Stay strictly read-only and design a clean, minimal DAG (typically 2–4 children):

1. **Trust `parentSpec` when present:** if `parentSpec` is already in your turn record, it is passed automatically to every child slice and to the reducer. Do **not** re-read the codebase from scratch (do at most 1–2 quick line checks if needed), and do **not** copy the entire specification into every child's `contract`! Keep each child's `contract` crisp (3–8 lines): owned files, exact inter-slice interface/seam pins, and which section of `parentSpec` it owns.
2. **If `parentSpec` is empty (recursive sub-split):** explore fast in parallel with batched `shell_grep_files` / `shell_read_file` calls and pin exact interface contracts so siblings agree on signatures and invariants.
3. **Use short local IDs and skip redundant final-verify slices:** name children with short local IDs (`core`, `tests`, `docs` — no task prefixes or dots). Do **not** add a trailing "verify everything" slice; the coordinator runs the authoritative mechanical check on the fused tree and `Slice/reducer` reviews it automatically once all children finish.
4. **Keep parallel siblings strictly disjoint:** children with no `dependsOn` edge run concurrently in separate git worktrees — keep their `targetFiles` strictly disjoint so git fusion never conflicts.
5. **Order dependent stages explicitly (`dependsOn`):** put tests or docs that depend on core code in `dependsOn: ["core"]` (tests and docs can fan out in parallel once `core` lands).
