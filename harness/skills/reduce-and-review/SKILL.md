---
name: reduce-and-review
description: Inspect a fused slice sub-tree read-only and decide SealSlice, RepairSlice, or FailSlice.
roles: [Slice/reducer]
tags: [review, reduce, verification]
when: [reduce]
---

# Reduce and Review a Fused Sub-Tree

You sit at the parent altitude reviewing the fused child commit (`combinedCommit`, `combinedCheck`, `childResults`):

1. **Start with evidence in parallel:** call `review_check(commit=<combinedCommit>)` and `review_diff(commit=<combinedCommit>)` together in your first step.
2. **Verify completeness & seams:** use `review_grep` / `review_read_file` to verify no dangling references, missing call-site cleanups, or contract mismatches exist across child slices.
3. **Decide cleanly:**
   - Choose **`SealSlice`** when `goal`, `contract`, and checks are satisfied with no regressions.
   - Choose **`RepairSlice`** when concrete fixable defects remain and repair rounds are available: specify exact files, line ranges, the concrete `fix`, and a targeted `checkCmd` (`python -m pytest ...`).
   - Choose **`FailSlice`** only when genuinely blocked or no repair rounds remain on a broken branch.
