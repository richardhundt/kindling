---
name: specify-slice
description: Expand a task brief into a testable problem-space specification, codebase map, and subsystem boundaries for Slice.
roles: [Slice/specifier]
tags: [specification, planning, scope]
when: [specify]
---

# Specify Scope (Slice Problem-Space Specification)

## Goal
Turn a short task brief into an unambiguous, testable **Problem-Space Specification**, **verified Codebase Map**, and **subsystem file boundaries** so downstream `Slice/worker` can either implement cleanly as a leaf or partition into a disjoint DAG of child slices without re-exploring the repository.

## Inputs
- `goal` / task brief and pre-hydrated Knowledge Base context in your turn record.

## Procedure
1. **Frame the problem:** read the brief and pre-hydrated context; extract user-visible requirements, acceptance criteria, and any invariants or doc rules.
2. **Locate code and tests:** call `shell_grep_files` in parallel on key symbols, error messages, and test modules from the brief.
3. **Ground in source truth:** call `shell_read_file(path, start_line=..., end_line=...)` in parallel on the matched ranges (50–120 lines per slice) to confirm exact file paths, line ranges, interfaces, and the repo-native test command.
4. **Author the specification:** stop calling tools and fill in the Output Template below.

## Output Template

```markdown
### 1. Problem Statement & Acceptance Criteria
- **Problem / Goal:** <1–2 sentences>
- **Acceptance Criteria:**
  - **AC1:** Given <precondition/input>, when <action>, then <observable output, state, or exception>.
  - **AC2:** <additional edge case or invariant>

### 2. Codebase Map & File Boundaries (Verified)
- `<path>:<start>-<end>` — `<Symbol>`: <factual summary of current behavior>
  ```
  <verbatim 3–6 line anchor from shell_read_file>
  ```
- **In-scope files:** `<source and test file paths>`
- **Natural subsystem seams (if multi-component):** `<independent file groups and shared interfaces>`

### 3. Verification Plan
- **Test files:** `<paths>`
- **Command (`shell_run`):** `<exact repo-native test command>`
- **Tests to add or update:**
  - <concrete test case proving AC1/AC2>

### 4. Edge Cases & Runtime Checks for Stage 2
- <specific interaction or runtime hypothesis for `Slice/worker` to confirm via `shell_run`>
```

## Guidelines
- **Stay in problem space:** define *what* must be true, *where* the code lives, and natural file seams; leave DAG partitioning and code edits to `Slice/worker`.
- **Make criteria falsifiable:** express every requirement as a concrete, testable behavior.
- **Cite verified facts only:** every path, symbol, and line range must come from `shell_grep_files` / `shell_read_file` in this turn.
- **Keep it concise:** aim for ~400–800 words (3–6 parallel tool turns).
