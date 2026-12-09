# Architecture Map (`primitives.yaml`), Repo-to-KB Sync, & Tiered Context Hydration

## Problem: Goldfish Amnesia vs. Environmental Context Rot

Autonomous coding agents start every turn with amnesia. Without a reliable map of an evolving repository, agents either:
1. Burn multiple turns grepping and reading large directory trees before making a decision, or
2. Miss existing subsystems/helpers and duplicate components, diverge from local invariants, or collide with sibling modules.

Conversely, dumping unbounded rules or long prose docs into every prompt causes **environmental context rot** — distracting small models, increasing token cost, and occasionally triggering behavioral regressions (for example, interactive-session repo notes instructing an agent to "ask a human before editing" causing an autonomous specifier to refuse an approved task).

Kindling solves this by separating **branch-coupled structural truth (Git)** from **indexed projection and operational memory (the Kindling Knowledge Base)**, paired with deterministic tiered context push.

---

## The Two-Plane Boundary

| Plane | Authoritative For | Artifacts | Why It Lives Here |
| --- | --- | --- | --- |
| **Git repository** | Structural map & durable contracts | `primitives.yaml` (or `.kindling/primitives.yaml`), architecture docs & ADRs, thin routing `AGENTS.md`, tests & linters | Moves atomically with code branches; mechanically verifiable in CI; never drifts across branches. |
| **KB — Synced Projection** | Fast indexed view of the repo map | `Project`, `Component`, `Document`, `Section` (imported via `kindling.makeup`) | Lets Kindling deterministically push the right slice of context *before* turn 1 and supports trigram `/search` over sections without loading entire files. |
| **KB — Operational Memory** | Cross-attempt & cross-task state | `Task`, `AcceptanceCriterion`, `PassNote` (`completed`, `remaining`, `dead_ends`), `Convention` (`pitfall`, `invariant`, `convention`) | Factory-internal state that does not belong in `git log`; cures attempt-to-attempt amnesia and captures reviewer-discovered gotchas immediately. |

### `primitives.yaml` Schema (Repo-Side Source of Truth)
Kindling's existing `src/kindling/makeup.py` already parses the compact `primitives.yaml` format:

```yaml
version: 1

groups:
  - id: core
    name: Core runtime

primitives:
  - id: slice-engine
    group: core
    name: Recursive slice engine
    summary: Protocol-driven specify, decompose, work, and reduce loop for complex tasks.
    code:
      - src/kindling/slice.py
      - protocols/slice.charter
    test_cmd: pytest -q tests/test_slice.py
    invariants:
      - Slice/reducer must refuse to seal when combinedCheck is failed.
    docs:
      - docs/slice-architecture.md
    adrs:
      - docs/decisions/0001-mechanical-checks.md
```

Design rules for `primitives.yaml`:
- Keep it **coarse and small**: prefer directory ownership roots (`src/pkg/sub/`) over exhaustive file lists.
- Do **not** treat it as a feature changelog — update it only when adding, removing, or materially reshaping a primitive, its ownership roots, or its linked docs/ADRs.
- Keep `AGENTS.md` (if present) as a thin structural routing index pointing to `primitives.yaml`, build/test commands, and architecture docs — never interactive-chat governance rules.

---

## Tiered Context Hydration Strategy

Rather than letting agents blindly explore or pushing everything indiscriminately, `KbHydrationCapability` (`src/kindling/hydration.py`) delivers context in three tiers.

### Tier 0 — Ontology-Derived KB Schema Summary (Static Instruction Prefix)
Rather than stuffing domain examples into tool descriptions or forcing models to spend a turn calling `knowledge_types`, derive a compact Markdown table directly from `ontology.yml` filtered to the active role's `:read` scopes and inject it once in the role's static instructions:

```markdown
### Knowledge Base (read-only via `knowledge_*` tools)
| Entity | Purpose | Relationships |
| --- | --- | --- |
| `Component` | Codebase primitive (`code`, `test_cmd`, `invariants`) | `part_of -> Project`, `<- describes Document`, `<- applies_to Convention` |
| `Document` / `Section` | Architecture docs & ADRs split by heading | `describes -> Component`, `section_of -> Document` |
| `Convention` | Distilled `invariant` / `pitfall` / `convention` rules | `applies_to -> Component`, `applies_to_project -> Project` |
| `Task` / `Slice` | Work items & recursive decomposition DAG (`outcome`, `commit`) | `of_project -> Project`, `slice_of -> Task`, `child_of -> Slice`, `depends_on -> Slice` |
```

- **Zero schema drift:** generated directly from `OntologyEntityType.description` and `OntologyRelationship` definitions in `ontology.yml`.
- **KV-cache friendly:** fixed per `(ontology, role)` so it stays in the cached prompt prefix across turns.
- **No blind probing:** tells the model upfront what kinds of facts and edges live in the KB, eliminating wasted `knowledge_types` calls.

### Tier 1 — Always-On Compact Component Catalog (`Plan`, `Triage`, `Slice/specifier`)
At turn start (`requests == 0`), push a compact, bounded table of all `Component` entities for the active `Project`:

```markdown
### Project Component Map (`kindling`)
- `slice-engine` (Core runtime) — `src/kindling/slice.py`, `protocols/slice.charter`: Recursive slice engine...
- `hydration` (Memory) — `src/kindling/hydration.py`: Deterministic neuro-symbolic KB pre-hydration...
```

- **Token budget:** ~1 line per primitive (~300–600 tokens even for a 30-component repo; hard-capped with a note to use `knowledge_search` if truncated).
- **Goal:** Give `Triage`, `Plan`, and `Slice/specifier` immediate whole-repo situational awareness before reading a single file so they reuse existing primitives, target the right `scopePaths`, and link tasks `about` relevant `Component`s.
- **No silent emptiness:** If the project has no `Component` map in the KB yet, emit a 1-line note (`No project component map synced in KB`) so the agent skips futile `knowledge_*` probing and goes straight to the repo.

### Tier 2 — Deterministic Path-Scoped Deep Hydration (`Work/worker`, `Work/reviewer`, `Slice/worker`, `Slice/reducer`)
Downstream execution roles operate on bounded file scopes (`scopePaths` on a `Slice`, or touched files in a workspace diff / `Task` `about` links).

1. **Longest-prefix matching:** Match every path in `scopePaths` (or workspace diff files) against `Component.code` entries using longest-prefix match, mirroring `classify-primitives` semantics.
2. **Union with explicit links:** Combine prefix-matched `Component`s with any `Component` explicitly linked via `Task --[about]--> Component`.
3. **Push only matched depth:**
   - Matched `Component` details (`summary`, `code`, `test_cmd`, `invariants`).
   - Linked `Document` paths + `Section` headings (an index, *not* full section bodies unless tiny) so the worker can pull specific sections via `knowledge_get` or read the doc directly if needed.
   - Active `Convention`s linked `applies_to` those `Component`s (and project-wide `applies_to_project` `Convention`s), capped by slot budget (`invariant > pitfall > convention`).
   - Task-scoped `AcceptanceCriterion` checklist and prior `PassNote`s (`completed`, `remaining`, `dead_ends`).

### Tier 3 — Anti-Rot & Freshness Loop
1. **Automatic Repo-to-KB Sync (`kindling.makeup`):**
   - Trigger `kindling.makeup` sync automatically when:
     - a project is onboarded (see `docs/project-onboarding.md`),
     - `ForgeSync` reconciles a project whose `primitives.yaml` commit SHA changed on the base branch, or
     - `Integrate` lands a merge batch whose diff touched `primitives.yaml` or any doc/ADR referenced by it.
   - Store the synced git SHA on `Project` (or an internal sync cursor) so unchanged commits are a fast no-op.
   - Preserve non-makeup links (`about`, `applies_to`) across diff-based updates (already guaranteed by `kindling.makeup`'s delta `POST /batch`).
2. **Mechanical Validator (`kindling makeup check`):**
   - Validate `primitives.yaml` in CI or pre-merge:
     - Schema valid (required fields, valid group IDs, unique primitive IDs).
     - Every `code`, `docs`, and `adrs` path exists in the checkout.
     - No doc listed under `adrs` without ADR status (or superseded ADR still linked).
     - Optional warning for large source directories uncovered by any `code` root.
3. **Convention Graduation (Breaking the Ratchet):**
   - Treat KB `Convention`s as short-to-medium-term operational memory with a fixed per-component slot cap.
   - When a `Convention` proves durable, graduate it into the repo as a unit test, linter rule, or ADR/doc linked from `primitives.yaml`, and delete the KB `Convention` via the Knowledge UI (`ui/src/knowledge.ts`) or CLI.

---

## Future Experiment Knob: Retrieval-Guided Hydration (`Tier 1.5`)

As repos grow beyond ~40–60 primitives or accumulate deep doc/ADR corpora, a fixed Tier-1 catalog may grow noisy or omit cross-cutting feature details that live inside doc sections or conventions.

We will treat **retrieval-guided hydration** as an explicit, measurable harness knob rather than an unverified default:

- **Config knob:** `hydration_mode: catalog | retrieval | hybrid` (default: `catalog` for Tier 1 + path-scoped Tier 2).
- **Mechanism (FTS / trigram first, semantic later):**
  - Start with Tinderbox's built-in trigram FTS (`GET /search`) — zero extra infrastructure — querying `Component`, `Document`/`Section`, and `Convention` using the task title/brief (for `Specify`/`Plan`) or slice `spec` (for `Worker`).
  - Later optionally evaluate embedding/semantic retrieval over the same corpus.
  - Inject top-`K` hits above a strict relevance threshold (`least >= 0.45`, `K <= 5`) clearly labeled as *"Potentially related components & docs (heuristic suggestions — verify before relying on them)"*.
- **Known Risk — Tangent Injection:**
  - False-positive retrieval hits can pull smaller models off-target into unrelated subsystems or tempt them to over-engineer scope.
- **Evaluation Plan (Meta-Harness A/B):**
  - Run `catalog` vs. `retrieval` vs. `hybrid` on the `evals/corpus.yml` benchmark suite, tracking:
    - Task pass rate (`train` + `holdout`),
    - Root specifier & worker token/turn efficiency,
    - Scope drift (files edited outside expected `Component.code` roots), and
    - Retrieval precision (fraction of suggested components actually read or referenced).

---

## Implementation Roadmap

1. **Extend `src/kindling/makeup.py`:**
   - Parse optional `test_cmd` and `invariants` fields on primitives into `Component` properties (already present in `ontology.yml`).
   - Add `kindling makeup check <path> --root <repo>` mechanical validator + expose `kindling makeup import` under `kindling` CLI.
2. **Add Tier-1 & Tier-2 hydration in `src/kindling/hydration.py`:**
   - Implement `hydrate_project_catalog(knowledge, project_id)` for `Plan`, `Triage`, and `Slice/specifier`.
   - Implement longest-prefix `match_components_by_paths(components, paths)` for `Slice/worker`, `Slice/reducer`, and `Work/*`.
   - Wire `KbHydrationCapability` into `Slice` roles alongside `Work` roles (with hard token/slot caps).
3. **Auto-sync hook:**
   - Trigger `kindling.makeup` sync on base-branch updates (`ForgeSync` / `Integrate` post-land) when `primitives.yaml` is present.
4. **Dogfood on Kindling:**
   - Add `primitives.yaml` to the `kindling` repo itself and verify end-to-end in the **Architecture** and **Knowledge** UI tabs.
5. **Follow-up Experiment (Tier 1.5):**
   - Implement `hydration_mode: retrieval | hybrid` over `GET /search` and benchmark against `catalog` in `kindling eval run`.
