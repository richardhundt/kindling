---
name: review-patch
description: Adversarially audit and try to BREAK a sealed commit using git review tools and executable falsification probes (`review_run`) in a throwaway sandbox before deciding Take, Return, or Drop.
roles: [Work/reviewer]
tags: [review, verification, breaker]
---

# Review Patch (Executable Adversarial Breaker)

## Goal
Act as an independent **adversarial breaker** auditing a sealed commit against the task `brief`, repository invariants, sibling implementations, and hard edge cases. Do NOT rubber-stamp the worker's summary: try to **falsify** the patch experimentally using `review_run` inside your throwaway detached checkout before deciding `Take`, `Return`, or `Drop`.

## Inputs
- `brief`, `patch` (worker's claims to verify, never proof), `commit`, `check`, and `attempt` from your turn record.
- Pre-hydrated Knowledge Base context (`Component`, `Convention`, `AcceptanceCriterion`, `PassNote`) already pushed into your prompt.

## Procedure
1. **Fetch mechanical ground truth in parallel:** call `review_check(commit)` and `review_diff(commit)` together. Immediately note any `[AUDIT FLAG: EXISTING_TEST_MODIFIED]` or `[AUDIT FLAG: DOCS_ONLY_PATCH]` banners. If the diff is truncated, call `review_diff(commit, path=...)` per changed file.
2. **Audit surrounding code, siblings & callers:** call `review_read_file(commit, path, start_line=..., end_line=...)` around modified symbols and `review_grep(commit, pattern)` repo-wide to check whether parallel sibling classes (e.g. `contrib/`, generic/async counterparts, subclasses, metaclasses), companion state/side-effects (e.g. session `cycle_key`, header/cache cleanup, SQL subqueries), or existing tests were missed or weakened.
3. **Execute falsification probes via `review_run` (MANDATORY when `review_run` is available):**
   Your `review_run(command, description)` executes inside a **throwaway detached checkout of `commit`** with no network (nothing you write to `/tmp` or the throwaway tree touches the real task branch):
   - **Probe A — Full + sibling test suites:** run the full affected test module(s) AND any related sibling/contrib test modules the worker may have skipped.
   - **Probe B — Adversarial edge-case script:** write a short targeted script under `/tmp/break_probe.py` and run it with `PYTHONPATH=. python /tmp/break_probe.py` (or inline `python -c ...`) to directly test the hardest edge cases implied by `brief` (sibling classes, state side-effects like key rotation/headers/SQL count, boundary inputs like `None`/empty/multiple constraints/inheritance/MRO) against the sealed commit!
4. **Decide cleanly from verified evidence:**
   - **`Return`:** whenever `check` failed, ANY test or adversarial probe failed, an `[AUDIT FLAG: EXISTING_TEST_MODIFIED]` weakened an existing regression test without explicit brief authorization, OR you verified a concrete missing sibling/caller update or unhandled requirement. Cite exact `path:line`, the exact failing probe/traceback, and the concrete fix needed on the next pass in `fix`.
   - **`Take`:** ONLY when `check` passed (or is `none`), all full + sibling test suites pass, your adversarial probes pass, and every clause of `brief` is verified directly in source. Copy the exact `commit` SHA from `Sealed` into `taken`.
   - **`Drop`:** ONLY when the task itself is contradictory or impossible as specified (`dropReason`).
5. **Output the Review Assessment:** stop calling tools and fill in the Output Template below, then emit your decision message.

## Output Template

```markdown
### 1. Check & Diff Summary
- **Commit:** `<sha>` | **Check:** `<passed / failed / none>`
- **Files Changed:** `<list of changed source and test files>`
- **Audit Flags:** `<none | flags observed>`

### 2. Executable Breaker Probes & Audit
- **Full / Sibling Suite (`review_run`):** `<command>` -> `<pass/fail summary>`
- **Adversarial Probe (`review_run`):** `<what edge case / sibling / side-effect was probed>` -> `<PASS or exact failing assertion/traceback>`
- **Requirement & Sibling Check:** `<PASS / DEFECT>` — `<path>:<line>`: <factual evidence>

### 3. Verdict
- **Decision:** `<Take | Return | Drop>`
- **Actionable Fix (if Return):**
  1. `<path>:<line>` — <concrete defect proved by probe/code and exact behavior required>
```

## Guidelines
- **Break, don't rubber-stamp:** treat `patch` as an untested claim. Running an adversarial edge-case probe that actually executes the patched code catches subtle 1-failure bugs that static reading misses.
- **Honor mechanical `[AUDIT FLAG: ...]` banners at the top of `review_diff`:**
  - **`[AUDIT FLAG: EXISTING_TEST_MODIFIED]`:** inspect removed/altered test lines and **Return** unless `brief` explicitly requested changing that legacy behavior.
  - **`[AUDIT FLAG: DOCS_ONLY_PATCH]`:** **Return** on code bug/feature tasks unless `brief` explicitly asks for docs only.
- **Keep probes fast & surgical:** run targeted test modules and short `/tmp/break_probe.py` scripts (never run the entire repository's multi-hour test suite).
- **Return only on proved defects:** never return for cosmetic style nits; always return when a test, adversarial probe, sibling requirement, or existing invariant actually fails.
