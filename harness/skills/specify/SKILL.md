---
name: specify
description: Expand a task brief into a testable problem-space specification and verified codebase map.
roles: [Work/specifier, Work/worker]
tags: [spec, planning]
---

# Specify (Problem-Space Specification)

## Goal
Turn a short task brief into an unambiguous, testable **Problem-Space Specification** (problem statement, falsifiable acceptance criteria, edge cases, and entry points) for `Work/explorer` (which performs exhaustive repo-wide solution-space cartography next) and `Work/worker`.

## Inputs
- `brief` (and `priorFix` if this is a follow-up pass) from your turn record.
- Pre-hydrated Knowledge Base context (`Component`, `Convention`, `AcceptanceCriterion`, `PassNote`).

## Procedure
1. **Frame the problem:** read `brief`, `priorFix`, and pre-hydrated context; identify the user-visible symptom, expected behavior, and any ruled-out dead ends.
2. **Locate entry code and full test suites:** call `shell_grep_files` in parallel on key symbols, error strings, or module names from the brief, and call `shell_list_files` on the affected test directory(ies) so every related test file and regression suite is accounted for.
3. **Ground in source truth:** call `shell_read_file(path, start_line=..., end_line=...)` in parallel on the matched ranges (50–120 lines per slice) to confirm exact file paths, line ranges, callers/subclasses, existing invariants that must not regress, and the repository's native test command.
4. **Author the specification:** stop calling tools and fill in the Output Template below.

## Output Template

```markdown
### 1. Problem Statement & Acceptance Criteria
- **Problem / Goal:** <1–2 sentences describing what is broken or requested>
- **Acceptance Criteria:**
  - **AC1:** Given <precondition/input>, when <action>, then <observable output, state, or exception>.
  - **AC2:** <additional edge case or regression invariant>

### 2. Codebase Map (Verified)
- `<path>:<start>-<end>` — `<Symbol>`: <factual summary of current behavior>
  ```
  <verbatim 3–6 line anchor from shell_read_file>
  ```
- **Related Callers / Subclasses:** `<path>:<line> (<Symbol>)`

### 3. Verification Plan
- **Test files:** `<paths>`
- **Command (`shell_run`):** `<exact repo-native test command>`
- **Tests to add or update:**
  - <concrete test case proving AC1/AC2>

### 4. Edge Cases & Runtime Checks for Stage 2
- <specific interaction or runtime hypothesis for Stage 2 to confirm via `shell_run`>
```

## Guidelines
- **Stay strictly in problem space:** define *what* must be true (acceptance criteria, invariants, edge cases) and verify the primary entry points; leave exhaustive repo-wide sibling cartography to `Work/explorer` and patch design/experimentation to `Work/worker`.
- **Make criteria falsifiable:** write acceptance criteria that translate directly into test assertions.
- **Cite verified facts only:** every path, symbol, line number, and anchor snippet must come from `shell_grep_files` / `shell_read_file` output in this turn.
- **Keep scope tight:** focus on requirements, invariants, and entry points rather than reading every sibling file end-to-end.

## Example

```markdown
### 1. Problem Statement & Acceptance Criteria
- **Problem / Goal:** `parse_items("")` raises `IndexError` instead of returning an empty list.
- **Acceptance Criteria:**
  - **AC1:** Given `""` or whitespace-only input, `parse_items()` returns `[]`.
  - **AC2:** Given `"a,b"`, `parse_items()` continues to return `["a", "b"]`.

### 2. Codebase Map (Verified)
- `src/pkg/parser.py:42-55` — `parse_items`: splits on `,` and unconditionally indexes `parts[0]`.
  ```python
  def parse_items(raw: str) -> list[str]:
      parts = raw.split(",")
      first = parts[0].strip()
  ```
- **Related Callers / Subclasses:** `src/pkg/cli.py:88 (load_args)`

### 3. Verification Plan
- **Test files:** `tests/test_parser.py`
- **Command (`shell_run`):** `pytest -q tests/test_parser.py`
- **Tests to add or update:**
  - `test_parse_items_empty_and_whitespace` covering `""` and `"   "`.

### 4. Edge Cases & Runtime Checks for Stage 2
- Verify how `cli.py:load_args` handles `[]` when the optional `--items` flag is passed empty.
```
