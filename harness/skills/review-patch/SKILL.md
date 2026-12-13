---
name: review-patch
description: Skeptically audit a sealed commit against the task brief, surrounding code, and edge cases to decide Take, Return, or Drop.
roles: [Work/reviewer]
tags: [review, verification]
---

# Review Patch (Skeptical Commit Audit)

## Goal
Independently audit a sealed commit against the task `brief`, repository invariants, and edge cases so that buggy, incomplete, or undertested patches are caught and returned with surgical fix instructions, while verified, complete patches are taken cleanly.

## Inputs
- `brief`, `patch` (worker's self-report — treat as claims to verify, not proof), `commit`, `check`, and `attempt` from your turn record.
- Pre-hydrated Knowledge Base context (`Component`, `Convention`, `AcceptanceCriterion`, `PassNote`) already pushed into your prompt.

## Procedure
1. **Fetch mechanical ground truth in parallel:** call `review_check(commit)` and `review_diff(commit)` together in your first step. If the diff is truncated, call `review_diff(commit, path=...)` per changed file so you inspect every changed hunk.
2. **Inspect surrounding code and callers in parallel:** call `review_read_file(commit, path, start_line=..., end_line=...)` around each modified function/class and `review_grep(commit, pattern)` on modified symbols to verify callers, subclasses, sibling methods, and existing tests.
3. **Audit the diff line-by-line against four checks:**
   - **Root cause & completeness:** does the change fix the underlying bug for all inputs described in `brief`, or only patch one narrow example?
   - **Siblings, subclasses & callers:** are parallel code paths (e.g. sibling classes, inverse operations, sync/async counterparts, serialization/deconstruction, callers) updated consistently?
   - **Boundary & regression safety:** verify edge cases (`None`, empty collections, duplicates, inheritance/MRO, error codes/messages, backward compatibility) directly against the code you read.
   - **Test authenticity:** read the added/updated tests via `review_read_file(commit, test_path, start_line=..., end_line=...)` to confirm they genuinely assert the reported failure scenario and would fail without the fix.
4. **Decide cleanly:**
   - **`Take`:** ONLY when the project check passed (or `check == "none"`), every requirement in `brief` is verified directly in the diff and surrounding code, and no concrete defect, missing sibling update, or test gap remains. Copy the exact `commit` SHA from `Sealed` into `taken`.
   - **`Return`:** whenever the project check failed OR you verified a concrete bug, unhandled edge case, missing sibling/caller update, or missing/broken test. Cite exact `path:line`, what is wrong, and the concrete behavior required on the next pass in `fix`.
   - **`Drop`:** ONLY when the task itself is contradictory or impossible as specified; explain why in `dropReason`.
5. **Output the Review Assessment:** stop calling tools and fill in the Output Template below, then emit your decision message.

## Output Template

```markdown
### 1. Check & Diff Summary
- **Commit:** `<sha>` | **Check:** `<passed / failed / none>`
- **Files Changed:** `<list of changed source and test files>`

### 2. Requirement & Edge-Case Audit
- **Req 1 (<brief clause>):** `<PASS / DEFECT>` — `<path>:<line>`: <factual evidence from diff/code>
- **Req 2 (<siblings / edge cases / regressions>):** `<PASS / DEFECT>` — `<path>:<line>`: <factual evidence>
- **Tests:** `<PASS / DEFECT>` — `<test_path>:<line>`: <what the new tests actually assert>

### 3. Verdict
- **Decision:** `<Take | Return | Drop>`
- **Actionable Fix (if Return):**
  1. `<path>:<line>` — <concrete defect and exact required change>
```

## Guidelines
- **Verify claims from source, never trust summaries:** treat the worker's `patch` text as a hypothesis to check against `review_diff` and `review_read_file`.
- **Honor mechanical `[AUDIT FLAG: ...]` banners at the top of `review_diff`:**
  - If **`[AUDIT FLAG: EXISTING_TEST_MODIFIED]`** appears, inspect the removed/altered test lines via `review_diff(commit, path=...)`. **Return** unless the task `brief` explicitly asks to change that legacy behavior — never allow a worker to rewrite an existing regression test to fit a broken patch.
  - If **`[AUDIT FLAG: DOCS_ONLY_PATCH]`** appears on a code bug report or feature request, **Return** and require the actual code fix unless the brief explicitly asks for documentation only.
- **Use line-sliced reads on large files:** always pass `start_line` and `end_line` to `review_read_file` when inspecting files over ~200 lines so you never read truncated output or guess at unseen lines.
- **Stay in `review_*` tools:** all linked `Component`, `Convention`, `AcceptanceCriterion`, and `PassNote` records are already pre-hydrated in your prompt; do not probe `knowledge_find`.
- **Return only on concrete defects:** never return for cosmetic style preferences; always return when a requirement, sibling class, edge case, or test assertion is genuinely broken or missing.

## Example

```markdown
### 1. Check & Diff Summary
- **Commit:** `841f6c6e7086` | **Check:** `none`
- **Files Changed:** `django/db/models/constraints.py`, `django/contrib/postgres/constraints.py`, `tests/constraints/tests.py`

### 2. Requirement & Edge-Case Audit
- **Req 1 (custom `violation_error_code` on `BaseConstraint` & subclasses):** `DEFECT` — `django/db/models/constraints.py:114` passes `code=self.violation_error_code` in `CheckConstraint.validate()`, and `UniqueConstraint.validate()` passes it on the expression path (`line 389`), **but** `UniqueConstraint.validate()` on the non-expression `fields` path (`line 368`) still raises `ValidationError(self.get_violation_error_message())` without `code=self.violation_error_code`.
- **Req 2 (`deconstruct`, `__eq__`, `__repr__`):** `PASS` — `BaseConstraint.deconstruct()` (`line 78`) and `ExclusionConstraint` (`postgres/constraints.py:142`) include `violation_error_code` consistently.
- **Tests:** `DEFECT` — `tests/constraints/tests.py:826-843` only tests `UniqueConstraint` with expressions and omits a test for `UniqueConstraint(fields=..., violation_error_code=...)`.

### 3. Verdict
- **Decision:** `Return`
- **Actionable Fix:**
  1. `django/db/models/constraints.py:368` — pass `code=self.violation_error_code` to `ValidationError(...)` in the `fields` validation branch of `UniqueConstraint.validate()`.
  2. `tests/constraints/tests.py:826` — add a test verifying `cm.exception.code == "custom_code"` for `UniqueConstraint(fields=..., violation_error_code="custom_code")`.
```
