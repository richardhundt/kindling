---
name: explore
description: Perform exhaustive read-only solution-space cartography (siblings, parallel classes, conventions, full test inventory) and produce a clean Solution-Space Dossier for Stage 2.
roles: [Work/explorer]
tags: [exploration, cartography, solution-space]
---

# Explore Solution Space (Read-Only Cartography)

## Goal
- **Initial cartography (`Mapped`):** Given the problem-space specification (`spec`) and task `brief`, perform an exhaustive read-only cartography of the **solution neighborhood** — finding every sibling/parallel implementation across the repository, every neighbouring convention/side-effect, and every existing regression test — so `Work/worker` starts in a fresh context with zero blind spots.
- **Targeted follow-up (`Explored`):** Given `exploreQuery` escalated mid-implementation by `Work/worker`, perform a fast, focused read-only investigation answering the exact question(s) with `file:line` evidence so the worker can resume cleanly.

## Inputs
- `brief`, `spec` (problem statement, acceptance criteria, entry points), `priorFix`, and pre-hydrated Knowledge Base context.

## Procedure
1. **Read the entry points in full context:** call `shell_read_file(path, start_line=..., end_line=...)` around the target functions/classes named in `spec`.
2. **Sweep repo-wide for sibling & parallel implementations (CRITICAL):** call `shell_grep_files` across the **entire source tree** for the exact method names, base classes, decorators, or helper functions being changed (e.g. `def get_or_create(`, `class .*Manager`, `get_session_auth_hash`). Check whether sibling modules (e.g. `contrib/`, generic/async/sync counterparts, subclasses) implement parallel code paths that also need the same fix.
3. **Inspect neighbouring conventions, constants & side-effects:** read surrounding methods in the same module(s) to record exact repository conventions (e.g. error return sentinels, MIME/mapping tables, session/cache rotation calls, header cleanup, `deconstruct`/`__eq__` parity).
4. **Inventory the full test suite & protected assertions:** call `shell_list_files` on all affected test directories and `shell_read_file` on relevant test files so you list:
   - Every test module/file covering this subsystem and its siblings.
   - Any existing regression test assertions that MUST remain intact (never modified or weakened to fit a new patch).
5. **Output the Solution-Space Dossier:** stop calling tools and fill in the Output Template below so all raw exploration noise is discarded before Stage 2 begins.

## Output Template

```markdown
### 1. All Affected Files & Sibling Implementations
- **Primary target:** `<path>:<start>-<end>` — `<Class.method>`: <role>
- **Sibling / parallel implementations found repo-wide:**
  - `<path>:<start>-<end>` — `<Class.method>`: <whether it shares the bug and needs updating>
  *(or "Verified via repo-wide grep `<pattern>`: no sibling implementations exist.")*

### 2. Neighbouring Conventions, Constants & Side-Effects
- `<path>:<line>`: <exact convention, sentinel value, mapping format, or side-effect call used by sibling code>

### 3. Full Test Inventory & Protected Existing Assertions
- **Full test command (`shell_run`):** `<repo-native command running ALL affected test modules>`
- **Test files:** `<complete list of related test files>`
- **Protected existing assertions (DO NOT weaken or rewrite):**
  - `<test_path>:<line> (<test_name>)`: <invariant it enforces>

### 4. Concrete Implementation Checklist for Stage 2
1. `<path>:<line>` — <exact change needed>
2. `<sibling_path>:<line>` — <parallel change if applicable>
3. `<test_path>` — <new unit test cases to add>
```

## Revision Mode (`Revised`)
When your enabled message is `Revised` (answering `NeedsRevision` from `Work/readiness`):
1. Read `revisionGaps` and `critique` carefully; your prior exploration memory is already restored, so skip unchanged files and do NOT re-copy the full original `dossier`.
2. Run focused parallel `shell_grep_files` / `shell_read_file` / `shell_list_files` calls to verify every concrete gap (missed sibling class, companion side-effect, test assertion, or convention).
3. Stop calling tools and output a crisp **`revisedDossier` addendum**:
   - **Gap-by-gap resolution** with exact `file:line` citations
   - **Additional files, sibling changes, and test commands** to merge into the implementation checklist

## Follow-Up Mode (`Explored`)
When your enabled message is `Explored` (answering `exploreQuery` from `Work/worker`):
1. Read `exploreQuery` plus the relevant parts of `spec` and `dossier`.
2. Run focused parallel `shell_grep_files`, `shell_list_files`, and `shell_read_file` calls targeting the exact symbols, callers, siblings, or failing test modules asked about.
3. Stop calling tools and return concise, line-referenced `exploreFindings`:
   - **Direct answer** to each question in `exploreQuery`
   - **Exact `file:line` citations** (siblings, callers, conventions, or protected test invariants)
   - **Recommended next action** for the worker

## Guidelines
- **Stay strictly read-only:** you have no edit or execution tools; your entire value is **completeness and precision of discovery**.
- **Search wide, report crisp:** run parallel `shell_grep_files` across the whole source tree (not just the directory mentioned in the brief), then distill findings into concrete `path:line` citations.
- **Protect existing tests:** explicitly flag any existing test assertions that might collide with a naive fix so `Work/worker` respects them instead of rewriting them.
