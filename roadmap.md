# Kindling Roadmap

Architectural thesis and planned extensions for Kindling and Tinderbox, revisiting the original "self-evolving software factory" goal through the lens of Tinderbox `0.5.0` (Medallion v2, Ontology `extensions`, and pluggable `PromotionClassifier`s).

---

## 0. Unifying Thesis: Everything Mutable Is an Empirical Belief

Kindling started with a static Firebox/Charter deployment (global `passes`, `max_depth`, `timeouts`, static prompt files in `harness/skills/`) plus an external offline Meta-Harness loop (`evals/iter-000..023`) that patched files on disk between runs. A single global budget constantly starved genuinely hard tasks while over-allocating trivial ones, forcing manual YAML edits and costly re-runs.

With Tinderbox `0.5.0`, **domain knowledge**, **control parameters**, and **cognitive artifacts** no longer need three separate mechanisms — they are all mutable empirical beliefs governed by one bi-temporal Medallion model inside a fixed constitutional frame:

| Mutable Layer | Examples | Gold (Constitutional Envelope) | Silver (Empirically Calibrated) | Bronze (Candidate Hypothesis) |
|---|---|---|---|---|
| **Domain Knowledge** | Conventions, repo pitfalls | Manifests (`primitives.yaml`), security invariants | Corroborated / witnessed / ROI-positive conventions | Single-pass observations |
| **Control Parameters** | `passes`, `max_depth`, `max_children`, `timeout`, `model_tier` | Hard safety & spend ceilings (max $/task, memory, wall time) | Learned `(Project/Component, kind, risk)` `OperatingProfile`s | Budget/granularity adjustments proposed from recent traces |
| **Cognitive Artifacts** | Prompts, skills, hydration templates | Charter protocol contracts & role scopes | Eval-verified / ROI-positive prompt & skill revisions | Candidate prompt/skill edits from reflection or Meta-Harness |

- **Fixed constitutional frame:** Charter protocols, Gate scopes, container sandboxes, and Gold hard ceilings.
- **Adaptive interior:** Medallion KB + pluggable Promoters, giving exact bi-temporal provenance (`/at/...`) of which conventions, operating profiles, and prompt versions ran on every task — and instant `revoke()` rollback on regression.

---

## 1. Self-Reflection Loop: Goldfish Actors, Elephant Reflector, Independent Promoters

Lessons from the Food Pantry experiments showed that letting execution agents write free-form reflections straight into a shared rulebook causes rule bloat, superstition, and habit inertia. The fix is **decoupling execution, reflection, and ratification** across three roles:

1. **Execution Actors (`planner`, `specifier`, `worker`, `reviewer`, `slice-*`) — strictly Goldfish:**
   - Fresh context every pass, hydrated strictly from **Gold + active Silver**.
   - Never exposed to raw unverified Bronze chatter; focused solely on executing the current task.
2. **`Reflector` (post-enactment consumer tailing `work.log` + `work.trajectories`) — configurably Elephant:**
   - Runs asynchronously after `Work`, `Slice`, or `Integrate` enactments finish.
   - **Why an Elephant (long context with periodic compaction) fits here:** cross-task pattern recognition (*"third merge conflict this week when sibling slices split schema + migration"*, *"second timeout on `Component:solver` while test failures were monotonically dropping"*) is exactly what persistent narrative memory excels at, whereas a purely stateless reflector sees only isolated enactments.
   - **Why an Elephant Reflector is safe:** it holds **only Bronze write permissions** — never `knowledge.silver:write` or `knowledge.gold:write`. Even if its compacted narrative drifts or over-reacts to noise, it can only *propose* Bronze hypotheses; it can never ratify them into live behavior. (Deployments that prefer zero persistent context can configure a stateless/deterministic Reflector instead.)
   - **In the limit — the "Factory Foreman":** because execution actors run at high frequency inside tight Charter protocols + Gold/Silver hydration, they can stay small, fast, cheap local models; the `Reflector` runs at low frequency (post-enactment / on escalation) where running the strongest available model is cheap and high-leverage — naturally evolving into the primary foreman interface the human operator talks to about escalations, structural fixes, and factory health.
3. **Independent `Promoters` (`tinderbox.promotion`) — deterministic gatekeepers:**
   - Hold `knowledge.silver:write` and evaluate Bronze proposals strictly on observable evidence (corroboration, task witnesses, ROI, eval replay) bounded by Gold ceilings.

### Concrete Learning Loops

- **Recurring review nitpicks:**
  - On `Returned` / `Merged`, the `Reflector` (or `Work/reviewer`) emits a **Bronze `Convention`** scoped to `(Component, target_role=Work/worker)` linked via `grounded_by` to the witness `Task`. One-off nitpicks expire quietly in Bronze.
  - On recurrence across ≥2 distinct tasks (or positive token ROI vs. rework passes), `promote-conventions` lifts it to **Silver**, hydrating future workers *before* they code.
  - **Mechanical nitpicks compile out of prose:** if tagged mechanically checkable (imports, formatting, type rules), the promoter escalates or opens a `Plan` proposal to add a deterministic lint/test rule to the repo's `check` command — dropping context cost to zero.

- **Decomposer granularity (`Plan` / `Slice`) & budget calibration:**
  - Granularity and budget errors leave objective telemetry fingerprints in `work.log` + `work.trajectories`:
    - *Too coarse / under-budgeted:* leaf slices hitting `timeout` / `max_turns` while making monotonic progress (new commits, shrinking failing-test count), high `attempt >= 2` rework, wide multi-component diffs.
    - *Too fine:* orchestration overhead exceeding execution (`tokens(coordinator + specifier + reducer) > tokens(worker)`), sibling slices colliding on shared files in `Slice/reducer` or `Integrate`, trivial leaf diffs.
    - *Thrashing vs. progress-clipped:* repeated identical errors terminate early (do not extend budget); monotonic progress clipped by a tight timeout emits a Bronze `OperatingProfile` calibration update (or bounded in-flight lease extension up to the Gold cap).
  - The `Reflector` updates two channels in **Bronze**:
    1. **Numeric (`OperatingProfile`):** scoped `(Component, kind, risk)` tweaks to `max_depth`, `max_children`, `passes`, `timeout`, or `model_tier` (ratified to Silver only across corroborated runs, bounded by Gold ceilings).
    2. **Qualitative (role-scoped `Convention`):** structural planning lessons (e.g., *"keep schema changes and migrations in the same slice"*) hydrated *only* into `Plan/planner` and `Slice/coordinator`.

---

## 2. Two-Stage Risk × Blast-Radius Gate (`Triage` → `Integrate`)

### Problem
`Triage/classifier` (System-1 decision model) estimates task `risk` **ex-ante** from issue text alone. A task banded `auto` / `low` at triage (*"fix small config typo"*) can still produce a wide or sensitive diff by the time the worker seals a patch.

### Design
Combine ex-ante triage risk with **ex-post, deterministic blast radius** at `Sealed` / `Integrate` time from git + the KB:

- **Stage 1 — `Triage` (`ex-ante risk`) gates compute:** selects the scoped `OperatingProfile` (model tier, pass/timeout budget) and decides whether to auto-assign or escalate to `olga`.
- **Stage 2 — `Review` / `Integrate` (`risk × blast_radius`) gates landing on `main`:** computes blast radius deterministically with zero LLM judgment:
  - Diff size (files changed, LOC added/deleted).
  - **Component spillover:** changed paths outside the task's linked `Component.code` globs (`primitives.yaml`).
  - **Sensitive paths & deletions:** migrations, auth/permissions/gate logic, CI workflows, deleted/weakened tests.
  - **Component criticality:** risk/criticality metadata declared via Ontology `extensions`.
- If `risk × blast_radius` exceeds the autonomous merge ceiling, `Integrate` **escalates for human review** (`rita` / `olga`) even when `Triage` originally banded the task `auto`.

---

## 3. Long-Running Medallion Governance (Bloat, Drift, and the Prevention Paradox)

### The Prevention Paradox
A long-running factory in a changing codebase faces three competing failure modes:
1. **Rule bloat & ossification:** keeping every lesson forever bloats context and preserves stale workarounds.
2. **Epistemic drift:** unsupervised self-promotion compounds small errors into confident dogma.
3. **Catastrophic amnesia (Prevention Paradox):** a guardrail that successfully prevents a rare catastrophe (*"never run destructive resets against a shared database"*) drives its own incident rate to **zero** — starving incident-driven TTL renewal until it silently expires right before disaster recurs.

### Design Principles (`risk = cost × exposure`)
Partition autonomy vs. supervision by **reversibility / blast radius**, not frequency alone:

- **Reversible, bounded-cost beliefs (routine conventions & profiles):**
  - Live in **Silver** with finite TTLs.
  - Silent expiry is a *feature*: forgetting an unused heuristic in a changing codebase is a cheap probe of whether the world still works that way (worst-case rediscovery cost is one returned pass). Zero human supervision required.
- **High-severity / irreversible lessons:**
  - Never silently expire. Fire `escalate` on **incident #1**, or decay on expiry into a periodic review prompt (*"still true? keep / compile / drop"*).
  - **Compile out of prose:** the preferred graduation target for a catastrophic lesson is a **structural constraint** — Gate scope, Charter guard, sandbox cap, linter, or regression test (zero context cost, 100% enforcement, loud CI failure if the architecture changes).
- **Persistent Silver vs. Constitutional Gold:**
  - Keep inductively learned beliefs in **Silver** with **applicability-based spaced-repetition TTL scaling** (e.g., `7d → 30d → 180d → None` when scoped work confirms relevance) rather than auto-promoting to Gold. Even at `ttl=None`, Silver remains falsifiable and revocable under `knowledge.silver:write` without handing autonomous promoters `knowledge.gold:write` over constitutional specs/manifests.
  - Reserve **Gold** for normative/human truth or deductively/cryptographically verified artifacts.

### Tinderbox Follow-Up (`0.5.1` candidate)
- Parameterize `source_tiers` on `Promoter` / `PromoterConfig` (default `("bronze",)`) to support multi-stage background promoters (`Bronze → Silver` and `Silver → Silver/Gold` for applicability-based TTL scaling or graduation) alongside `evaluate_and_apply`.

---

## 4. Token-Currency `ROIPromoter` for Kindling

Put carrying cost and avoided rework in one observable currency already recorded in `work.trajectories` and `work.log` (tokens or rework passes):

- **Carrying cost:** `tokens(artifact) × projected_hydrations_over_ttl` within its scope (`Project` vs. `Component` vs. `Role`) — naturally penalizing verbose, overly broad prose.
- **Observed benefit:**
  - *Low-to-medium volume (retrospective proxy):* `incidents × median_rework_pass_tokens` for distinct tasks linked via `grounded_by` that suffered `Returned` or `MergeFailed`.
  - *High-impact / project-wide rules & skills (offline replay):* replay against the frozen `kindling eval` corpus (`benefit = tokens/passes saved on fixed tasks`, `cost = prompt tokens added + regressions`).
  - *High-volume factories (canary split):* 50/50 hydration split on matching tasks; promote when Δ pass-1 merge rate beats carrying cost.

Compose via `AllOfPromoter([WitnessPromoter(...), ROIPromoter(...)])` so conventions, profiles, and skills must be both grounded to finished work and net-positive in their scope.

---

## 5. High-Stakes / Regulated Workflow Patterns (Finance, Healthcare)

The same primitives generalize directly to regulated domains requiring auditable, risk-proportional belief boundaries:

- **Schema-level risk tagging:** declare `impact` / `blast_radius` / `regulatory_class` on `EntityType` and `Property` via Tinderbox Ontology `extensions.<domain>`.
- **Calibrated extraction gates:** combine `ConfidencePromoter` + `logit_calibrated_score` / `expected_distribution_score` (catching overconfident VLM/LLM self-ratings via token logprobs) with `risk = cost × exposure` to set per-type `min_promote` and `min_escalate` bands.
- **Full audit trail:** bi-temporal `entity_versions` (`valid_time × transaction_time`) plus structured `Grounding` (`scheme`, `score`, `refs`, `verifier`, `metadata`) answer *"what did the system believe at time $t$, on what evidence, and who authorized promoting or revoking it?"*
- **Escalation as workflow:** route `PromotionDecision(action="escalate")` through `on_escalate` into Charter dual-control approval enactments rather than polluting `RecordStatus`.

---

## 6. Vertical Epistemic LID & Bidirectional Clarification Channels

### Beyond Unidirectional Top-Down Decomposition
Horizontal file-splitting (`Slice` carving a multi-file task into parallel leaf worktrees) only applies when a task naturally partitions across files. Subtle single-file bugs expose a different failure mode: a zoomed-in Goldfish worker hits an unexpected fork in the code (competing branches, unclear backward-compatibility invariants, sibling class semantics) with **no upward channel** — forcing it either to coin-flip silently or to overload its context and spiral (`65k`-token rumination). Meanwhile, a read-only same-size reviewer asked to mentally simulate compiler/ORM semantics from a static diff hits a non-LID ceiling.

### Two Complementary Topology + Skills Levers (Testable Without Model Upgrades)
1. **Vertical epistemic decomposition (executable LID stages):**
   - Split single-concern work vertically across fresh-context Goldfish steps where every stage has one concrete, executable objective:
     - **Reproducer** (`shell_run`): write a minimal failing test covering the ticket + boundary variants and prove it fails before production edits.
     - **Root-Cause Tracer** (read-only): given only the failing test + traceback, map the exact call chain, siblings, and callers.
     - **Implementer** (`shell_run`): apply the minimal edit until the reproducer and module tests pass.
     - **Adversarial Breaker** (`shell_run`, replacing or augmenting read-only review): assume the patch hides an edge-case defect; write and **execute** targeted adversarial tests (sibling classes, inverse paths, null/empty/inheritance/SQL boundaries) and return concrete failing tests + tracebacks to the Implementer.
2. **Bidirectional upward escalation channels across abstraction layers:**
   - Add bounded upward clarification edges in Charter (`Worker → Specifier.AskClarification`, `ChildSlice → ParentSlice.AskParent`, escalating to a **root Elephant Foreman** and ultimately the **human operator** when the brief + KB are genuinely underspecified):
     - **Why this fits LID:** noticing an obscure ambiguity unprompted from high altitude is hard, and resolving architectural intent while knee-deep in 30 implementation tool calls dilutes attention. Answering a pointed, code-evidenced question (*"At `file:line`, should branch A or B apply?"*) from a clean zoomed-out lens holding only `brief`, `AcceptanceCriterion`, and `Component` invariants is dramatically cleaner.
     - **Falsifiable convergence:** every resolved clarification can append a concrete `AcceptanceCriterion` to the KB so downstream `Reviewer` / `Adversarial Breaker` stages verify it mechanically.
     - **Reflector synergy:** repeated clarifications on the same ambiguity across tasks become high-signal input for the `Reflector` to propose a Bronze `Convention`.
3. **Automation discipline in `SKILL.md` (local-decision vs. escalate policy):**
   - To preserve automation and avoid noisy escalation chatter, `SKILL.md` procedures must draw an explicit, testable boundary:
     - **Decide locally (never escalate):** standard idioms verifiable from existing tests/callers, deterministic compiler/test errors, implementation mechanics inside the pinned contract.
     - **Escalate upward (bounded, e.g. `max_clarifications: 2`):** genuinely conflicting sibling contracts, underspecified public behavior with observable trade-offs, or scope spillover into critical/unowned components — always carrying exact `path:line` evidence and a 2-option concrete proposal so the parent lens can answer in one turn.
