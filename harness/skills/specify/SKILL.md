---
name: specify
description: Produce a problem-space specification and factual codebase map using a fixed template.
roles: [Work/specifier, Work/worker]
tags: [spec, planning]
---

# Procedure

Follow these four steps in order:

1. Read the task brief, `priorFix`, and pre-hydrated context in your turn record.
2. Call `shell_grep_files` in parallel on the key symbol, error, or feature names from the brief to locate the relevant source files and test files.
3. Call `shell_read_file(path, start_line=..., end_line=...)` in parallel on the matched line ranges (50–120 lines per slice) to confirm exact symbols, line numbers, callers, and test commands.
4. Stop calling tools and output the filled template below.

# Output Template

## 1. Requirements & Acceptance Criteria
- **Problem / Goal:** <1–2 sentences summarizing what is broken or requested>
- **Required Behavior:**
  - <concrete input/state -> expected output, side effect, or exception>
- **Invariants to Preserve:**
  - <existing contracts, APIs, or behaviors that must remain unchanged>

## 2. Factual Codebase Map
- `<path>:<start>-<end>` — `<Class/Function>`: <what this code currently does>
  ```
  <verbatim 3–6 line anchor copied from shell_read_file>
  ```
- **Related Callers / Subclasses:** `<path>:<line> (<Symbol>)`

## 3. Existing Tests & Verification
- **Test file(s):** `<paths>`
- **Verification command (`shell_run`):** `<exact repo-native test command>`
- **Test cases to add or update:**
  - <1–3 concrete test cases proving the requirement>

## 4. Runtime Checks for Stage 2
- <1–3 concrete behaviors or edge cases for Stage 2 to verify experimentally via `shell_run`>
