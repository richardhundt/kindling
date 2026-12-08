# Knowledge Base Editor & Anti-Rot Pruning Design

## Motivation: Preventing Environmental Context Rot

In long-running autonomous software factories, agents that write persistent memory, rules, or "learnings" exhibit a directional ratchet: whenever an agent hits an edge case, it adds a new guardrail or convention, but agents almost never delete rules that become obsolete, overly broad, or mutually contradictory. Over time the shared environment accumulates enough conflicting constraints to slow down or stall the plant — a persistent, compounding form of context rot.

Kindling addresses this in two layers:
1. **Operator visibility and direct CRUD (Phase 1):** an ontology-driven **Knowledge** editor in the Web UI so an operator or lead can inspect, create, edit, relink, and delete any KB entity or edge at any time.
2. **Structural anti-rot & scheduled pruning (Phase 2):** scope separation, propose-vs-ratify governance on cross-task rules, hard hydration slot budgets, and automated janitor / ablation audits.

---

## Phase 1: Ontology-Driven KB Editor in the Web UI

### Backend API (Already Present in Tinderbox `knowledge-routes`)
No new backend endpoints are required for Phase 1. Tinderbox already exposes full schema-introspective, scope-gated CRUD:

| Endpoint | Purpose |
| --- | --- |
| `GET /ontology` | Returns `entity_types` (identity, required, property types), `relationships` (`type`, `source`, `target`), and `enumerations` (values + descriptions). |
| `GET /scopes` | Returns active role scopes (`<EntityType>:read`, `<EntityType>:write`) so the UI enables Create / Edit / Delete controls only when permitted. |
| `GET /entities/{type}` | List entities of a type (supports filtering/ordering/limit). |
| `GET /entities/{type}/{id}` | Fetch one entity's full property map. |
| `PUT /entities/{type}/{id}` | Create or replace an entity (validated against `ontology.yml`). |
| `PATCH /entities/{type}/{id}` | Partial update of properties. |
| `DELETE /entities/{type}/{id}` | Delete an entity and its incident links (`204`). |
| `GET /links` | Inspect incoming and outgoing links for an entity (`source_type`/`source_id` or `target_type`/`target_id`). |
| `PUT /links` | Create a typed relationship edge (`{type, source, target}`). |
| `DELETE /links` | Remove a typed relationship edge (`204`). |
| `GET /search` | Full-text search across KB entities. |

### Frontend Architecture (`ui/src/`)
Follows Kindling's existing Lit + Web Awesome (`<wa-*>`) component pattern (`ui/src/parts.ts`, `ui/src/plans.ts`, `ui/src/trajectory.ts`):

1. **Client additions in `ui/src/api.ts`:**
   - Typed `Ontology`, `OntologyEntityType`, `OntologyProperty`, `OntologyRelationship`, `OntologyEnumValue`.
   - Methods: `ontology()`, `scopes()`, `entities(type, params?)`, `entity(type, id)`, `putEntity(type, id, props)`, `patchEntity(type, id, props)`, `deleteEntity(type, id)`, `links(params)`, `putLink(link)`, `deleteLink(link)`, `searchKnowledge(query)`.

2. **New component `ui/src/knowledge.ts` (`<kindling-knowledge>`):**
   - **Left rail — Entity Type selector:** lists every type from `GET /ontology` with live entity counts and a quick filter. Highlights high-churn neuro-symbolic types (`Convention`, `AcceptanceCriterion`, `PassNote`, `Component`) alongside core types (`Project`, `Task`, `Document`, `Section`).
   - **Top bar:** global search box (`GET /search`), type filter, "+ New `<Type>`" button (gated on `<Type>:write` in `GET /scopes`), and a "Refresh" action.
   - **Main table:** displays `id`, key summary columns (auto-selected from `name` / `title` / `summary` / `statement` / `kind` / `status` / `path`), and quick Delete icon button with confirmation dialog.
   - **Inspector / Editor drawer (`<wa-drawer>`):**
     - **Dynamic property form** generated directly from the entity's `OntologyProperty` schema:
       - `identity: true` → text input on create, read-only badge on edit.
       - Enum type (matches `ontology.enumerations`) → `<wa-select>` populated with enum values and descriptions as help text.
       - `type: boolean` → `<wa-switch>`.
       - `type: integer | float` → numeric `<wa-input>`.
       - `type: json` → monospace `<wa-textarea>` with live JSON syntax validation before save.
       - Long text (`brief`, `spec`, `patch`, `text`, `statement`, `dead_ends`, `completed`, `remaining`) → multi-line `<wa-textarea>`.
     - **Relationships panel:** lists outgoing and incoming links from `GET /links`, with one-click unlink (`DELETE /links`) and an "Add link" picker filtered to valid `ontology.relationships` where `source` or `target` matches the current entity type.
     - **Danger zone:** "Delete entity" button (requires explicit confirmation; warns if the entity has incoming/outgoing links).

3. **Navigation integration in `ui/src/app.ts`:**
   - Add `"knowledge"` to `type View` and a **Knowledge** navigation item in the `<wa-page>` sidebar (visible to any signed-in role with at least one entity `:read` scope; write actions gated per entity type via `GET /scopes`).
   - Add a quick "Open in KB" deep link from Task detail drawers (`AcceptanceCriterion`s and `PassNote`s) and Architecture view (`Component`s and `Convention`s).

### Role Permissions Check
`setup.sh` already grants `operator` (`oscar`) full `:read` and `:write` on `Project`, `Component`, `Document`, `Section`, `AcceptanceCriterion`, `PassNote`, and `Convention` (and `Task:read`), and grants `Work/lead` (`olga`) `:read/:write` on `Project`, `Task`, `AcceptanceCriterion`, `Convention` (plus `PassNote:read`). If `operator` should also be able to delete/edit `Task` records directly, grant `Task:write` to `operator` in `setup.sh` (optional — leaving `Task` log-owned via `bridge` avoids drift between `work.log` and KB).

---

## Phase 2: Structural Anti-Rot & Automated Knowledge Pruning

Once the operator has direct CRUD in the UI, add lightweight structural safeguards so the KB stays lean between manual sweeps:

### 1. Blast-Radius Separation (Task-Scoped vs. Global)
- **Task-scoped (`PassNote`, `AcceptanceCriterion`):** only ever hydrated for their owning `Task`. Never bleed across unrelated tasks. Can be archived or pruned automatically once a task reaches terminal `done` / `dropped`.
- **Cross-task (`Convention`, `Component.invariants`):** the dangerous surface where environmental rot accumulates. Keep strict governance here.

### 2. Propose vs. Ratify Lifecycle on `Convention`
Extend `Convention` in `ontology.yml` with lifecycle & provenance metadata:
- `status: ConventionStatus` (`proposed | active | deprecated`)
- `source`: already present — require task/commit/PR provenance when agents create a `Convention`
- `last_verified`: ISO timestamp or commit SHA when last confirmed relevant
- `hit_count` (optional): incremented when pre-hydrated or cited

Rules:
- `Work/worker` continues to have **no** `Convention:write` scope (cannot legislate global rules).
- `Work/reviewer` writes new `Convention`s as `status: proposed` only; `KbHydrationCapability` hydrates **only** `status: active` (or unset for legacy records).
- The Knowledge UI adds a **"Proposed Conventions"** review queue where the operator can one-click **Ratify** (`active`), **Edit**, or **Reject** (delete).

### 3. Hard Hydration Slot Budgets (`src/kindling/hydration.py`)
Cap injected cross-task context deterministically so prompt size stays bounded even if the KB grows:
- Max `N` active `Convention`s per component (e.g., `8`) and per project (e.g., `6`), sorted by `kind` priority (`invariant > pitfall > convention`) then recency.
- Max `K` most recent `PassNote`s per task (e.g., last `5` passes) with per-field character caps.
- Fixed slot budgets turn knowledge accumulation into a *replacement/consolidation* pressure rather than unbounded append.

### 4. Scheduled Janitor & Empirical Ablation (`tinderbox.schedule`)
- **Idle Janitor cron** (`when_idle: true`): periodically inspects active `Convention`s and `Component.invariants` against the current repository checkout, flagging entries that reference deleted files/symbols, duplicate another convention, or contradict current tests as `deprecated` (or opening a review item in the Knowledge UI).
- **Meta-Harness ablation:** periodically run a candidate evaluation with individual `Convention`s or groups masked out; if pass rate and friction do not degrade, recommend pruning them.

---

## Implementation Checklist (When Ready)
- [ ] Add ontology/entity/link/search methods and types to `ui/src/api.ts`.
- [ ] Build `<kindling-knowledge>` in `ui/src/knowledge.ts` with schema-driven form, link editor, search, and scope-gated delete.
- [ ] Wire `"knowledge"` tab into `ui/src/app.ts` and rebuild `ui/dist` (`npm run build`).
- [ ] Add Playwright or API-level tests verifying entity create/edit/link/delete flows under `operator` and `Work/lead` scopes.
- [ ] (Phase 2) Add `ConventionStatus` (`proposed | active | deprecated`) + `last_verified` to `ontology.yml`, filter `active` + slot caps in `src/kindling/hydration.py`, and add the Proposed Conventions queue to `<kindling-knowledge>`.
