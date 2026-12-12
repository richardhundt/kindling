---
name: specify-slice
description: Produce a problem-space specification and factual codebase map for Slice using a fixed template.
roles: [Slice/specifier]
tags: [specification, planning, scope]
when: [specify]
---

# Procedure

Follow these four steps in order (aim for 3–6 parallel tool turns):

1. Read the task brief and pre-hydrated context in your turn record.
2. Call `shell_grep_files` in parallel on key symbols, error messages, and test modules from the brief to find the relevant source and test files.
3. Call `shell_read_file(path, start_line=..., end_line=...)` in parallel on the matched ranges (50–120 lines per slice) to confirm exact file paths, line numbers, interfaces, and existing tests.
4. Stop calling tools and output the filled template below.

# Output Template

## 1. Requirements & Acceptance Criteria
- **Problem / Goal:** <1–2 sentences>
- **Required Behavior:**
  - <concrete input/state -> expected output, side effect, or exception>
- **Invariants & Contracts:**
  - <existing contracts, public signatures, or doc rules that must remain consistent>

## 2. Factual Codebase Map & File Boundaries
- `<path>:<start>-<end>` — `<Class/Function>`: <what this code currently does>
  ```
  <verbatim 3–6 line anchor copied from shell_read_file>
  ```
- **In-scope files:** `<list of source and test files>`
- **Natural subsystem seams (if multi-component):** `<independent file groups and shared interfaces>`

## 3. Existing Tests & Verification
- **Test file(s):** `<paths>`
- **Verification command (`shell_run`):** `<exact repo-native test command>`
- **Test cases to add or update:**
  - <1–3 concrete test cases proving the requirement>

## 4. Runtime Checks for Stage 2
- <1–3 concrete behaviors or edge cases for Stage 2 to verify experimentally via `shell_run`>
