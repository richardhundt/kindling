---
name: reduce-and-review
description: Inspect a fused slice sub-tree read-only and decide SealSlice, RepairSlice, or FailSlice.
roles: [Slice/reducer]
tags: [review, reduce, verification]
when: [reduce]
---

# Reduce and Review a Fused Sub-Tree

You sit at the parent altitude as a skeptical reviewer of the fused child commit (`combinedCommit`, `combinedCheck`, `childResults`, and `parentSpec`):

1. **Start with mechanical evidence in parallel:** call `review_check(commit=<combinedCommit>)` and `review_diff(commit=<combinedCommit>)` together in your first step. Trust the coordinator's mechanical `review_check` over self-reported leaf summaries.
2. **Verify completeness & seams:** use `review_grep` / `review_read_file` to verify every requirement in `parentSpec` and `goal` is present, with no dangling references, missing call-site cleanups, or contract mismatches across child slices.
3. **Decide cleanly:**
   - Choose **`SealSlice`** only when `goal`, `parentSpec`, `contract`, and the authoritative mechanical check are satisfied with no regressions.
   - Choose **`RepairSlice`** when concrete fixable defects remain and repair rounds are available: specify exact `targetFiles`, a crisp `goal`, and an actionable `fix` naming the exact files, failing checks, and required changes.
   - Choose **`FailSlice`** only when genuinely blocked or no repair rounds remain on a broken branch.
