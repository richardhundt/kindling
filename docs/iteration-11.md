# Iteration 11: Task Triage & Policy Banding (`DecisionActor`)

## Goal

Add a verified **`Triage`** protocol and YAML-configurable policy banding layer to Kindling, powered by Tinderbox's stock `decision` plugin (`DecisionActor` over `/v1/systemone`) when composed with `triage-decision.yml`:
1. **`Triage` protocol (`protocols/triage.charter`, `protocols/triage.protocol.json`):** `lead -> classifier.Submit`, `classifier -> policy.Classify(kind, priority, risk, actionable, confidence)`, `policy -> lead.Proceed` (auto-eligible) or `policy -> lead.Escalate` (needs human judgement), and `lead -> policy.Decide(proceed | deferred | dropped)`. Verified by `flint-lang` as both `safe: true` (`transfer`) and `completes: proved` (`one enactment`).
2. **Discrete ontology descriptions (`ontology.json`):** `TaskKind`, `Priority`, `Risk`, `TriageBand`, and `TriageDecision` enumerations with descriptions shared directly between the KnowledgeBase schema and `DecisionActor` (matched automatically by exact value set), plus numeric `confidence: float` on `Task`.
3. **Configurable `Policy` service (`src/kindling/triage.py`):** `Policy(RoleActor[PolicyConfig])` bands classifications via YAML rules (`min_confidence`, `auto_risks`, `auto_priorities`, `auto_kinds`, `require_actionable`) and, when `auto_assign: true`, automatically hands `Proceed` tasks off to pass 1 of `Work` via `DispatchFinished` + crash-safe startup log scan.
4. **Composable decision-model patch (`triage-decision.yml` + `prompts/triage/`):** replaces the offline heuristic `classifier` function with Tinderbox's stock `name: decision` plugin (`confidence: confidence`, friction 038) backed by any `/v1/systemone` decision model endpoint—keeping confidence banding 100% in-band with zero parked turns.

## The story

1. Olga switches her active session role to `Triage/lead` in one click via `PATCH /session` (no sign-out or key re-entry, friction 016) and submits a task (`Triage/Submit`).
2. `Triage/classifier` classifies the task's `kind` (`bug|feature|refactor|docs|chore`), `priority` (`P0..P3`), `risk` (`low|medium|high`), and `actionable` (`Boolean`) in a single `/v1/systemone` request—or deterministically offline via `kindling.triage:classifier`.
3. `Triage/policy` evaluates the classification against YAML-configured rules:
   - **Auto band (`Proceed`):** actionable, low-risk, non-P0 tasks finish `Triage` with `band="auto"`, `decision="proceed"`. When `auto_assign: true`, `Policy` automatically opens pass 1 of `Work` (`assigned_by="Triage/policy"`).
   - **Escalated band (`Escalate`):** vague (`actionable=False`), high-risk, or `P0` tasks escalate to `Triage/lead`, who closes the enactment with `Decide` (`proceed`, `deferred`, or `dropped`) and an `overrideNote`.
4. The bridge projects `kind`, `priority`, `risk`, `actionable`, `confidence`, `triage_band`, `triage_decision`, and `triage_reason` onto the `Task` entity in the knowledge base.
5. Low-confidence answers (`confidence < policy.min_confidence`) flow in-band into `Triage/policy` → `Escalate` for `Triage/lead` to decide, never parking a deterministic decision role (friction 038 closed).

## Done means

- [x] `protocols/triage.charter` compiles cleanly to `protocols/triage.protocol.json` with `safe: true` and `completes: proved` (`tests/test_protocol.py`).
- [x] `ontology.json` defines `TaskKind`, `Priority`, `Risk`, `TriageBand`, `TriageDecision` and `Task` triage properties; bridge maps `Classify`, `Proceed`, `Escalate`, `Decide`.
- [x] `src/kindling/triage.py` implements `classifier` (offline fallback), `evaluate`, `PolicyConfig`, and `Policy` (`auto_assign` via `DispatchFinished` + startup recovery).
- [x] `triage-decision.yml` + `prompts/triage/{state,value}.jinja` compose stock `name: decision` cleanly over `tinderbox.yml` without duplicating ontology descriptions.
- [x] `tests/test_triage.py` verifies: auto-band vs escalated flows (`T-bug`, `T-vague`, `T-risk`, `T-p0`), 1-click `PATCH /session` role switch to `Triage/lead`, YAML policy rule override + `auto_assign: true` end-to-end into `Work` -> `Merged(done)`, and stock `DecisionRole` (`confidence: confidence`) over a local `/v1/systemone` HTTP stub including in-band low-confidence escalation with zero parked turns.
- [x] Live `/v1/systemone` smoke test verified against a real decision model endpoint (`Triage/classifier` -> `Triage/policy` end-to-end).
- [x] Full Kindling test suite passes and `pyright` reports 0 errors.
