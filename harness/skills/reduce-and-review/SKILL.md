---
name: reduce-and-review
description: Audit a fused slice sub-tree read-only and decide SealSlice, RepairSlice, or FailSlice.
roles: [Slice/reducer]
tags: [review, reduce, verification]
when: [reduce]
---

# Reduce and Review a Fused Sub-Tree

## Goal
Audit the fused child commit (`combinedCommit`, `combinedCheck`, `childResults`, and `parentSpec`) from the parent altitude to catch cross-slice seam defects, missing requirements, or check failures, and decide `SealSlice`, `RepairSlice`, or `FailSlice`.

## Inputs
- `goal`, `parentSpec`, `contract`, `combinedCommit`, `combinedCheck`, `childResults`, and remaining repair rounds from your turn record.
- Pre-hydrated Knowledge Base context (`Component`, `Convention`, `AcceptanceCriterion`).

## Procedure
1. **Fetch mechanical evidence in parallel:** call `review_check(commit=<combinedCommit>)` and `review_diff(commit=<combinedCommit>)` together in your first step (use `review_diff(commit=<combinedCommit>, path=...)` per file if truncated). Trust `review_check` over self-reported leaf summaries.
2. **Audit seams & completeness in parallel:** call `review_read_file(commit=<combinedCommit>, path=..., start_line=..., end_line=...)` and `review_grep(commit=<combinedCommit>, pattern=...)` to verify every requirement in `parentSpec` and `goal` is present across child boundaries with no dangling imports, mismatched signatures, or missed call-site cleanups.
3. **Decide cleanly:**
   - **`SealSlice`:** when `goal`, `parentSpec`, `contract`, and `review_check` are satisfied with no regressions.
   - **`RepairSlice`:** when concrete fixable defects remain and repair rounds are available; specify exact `targetFiles`, a crisp `goal`, and an actionable `fix` naming exact `path:line`, failing checks, and required changes.
   - **`FailSlice`:** only when genuinely blocked or no repair rounds remain on a broken branch.
4. **Output the Reduction Assessment:** stop calling tools and fill in the Output Template below, then emit your decision message.

## Output Template

```markdown
### 1. Fused Commit & Check
- **Combined Commit:** `<sha>` | **Combined Check:** `<passed / failed / none>`

### 2. Seam & Completeness Audit
- **Parent Spec Coverage:** `<PASS / DEFECT>` — `<path>:<line>`: <factual evidence>
- **Cross-Slice Seams:** `<PASS / DEFECT>` — `<path>:<line>`: <interface/caller alignment>

### 3. Verdict
- **Decision:** `<SealSlice | RepairSlice | FailSlice>`
- **Repair Scope (if RepairSlice):** `targetFiles=[...]` — <exact defect and required fix>
```

## Guidelines
- **Final-round discipline:** when only **1 repair round remains**, never gamble a green `combinedCheck == "passed"` tree on non-blocking test polish (seal if all contract requirements are met); when `combinedCheck == "failed"`, scope the final repair strictly to the exact failing tests/errors without bundling speculative new test suites.
- **Use line-sliced reads:** pass `start_line` and `end_line` to `review_read_file` on large files to avoid truncation.
- **Stay in `review_*` tools:** rely on pre-hydrated KB context instead of blind `knowledge_find` probes.
