# Recursive `Slice` Protocol: In-Band LID Compositional Decomposition

## Motivation: Locally In-Distribution (LID) Compositional Generalization

Monolithic long-horizon turns push language models out of distribution as context length and step count grow (e.g., 50-step single-pass turns bloating past 80k output tokens and timing out, or temporal `Checkpoint` passes repeating full-repo discovery 3× across passes).

Drawing on the **Recursive Language Model (RLM)** / **Locally In-Distribution (LID)** framing (*harnesses as compositional generalizers*):
- **Every LLM call** should stay short, focused, and locally in-distribution (e.g., 6–12 steps over 1–3 files and one concrete sub-goal).
- **The symbolic environment** (Git branches, Knowledge Base, and Charter's durable log) carries the unbounded macro-horizon state across calls.
- **In-band vs. out-of-band boundary:**
  - **In-band (Charter protocols):** anything that mutates durable state (commits, slices, merges, reviews), crosses trust/RBAC boundaries, requires formal safety/completion proofs, or benefits from crash-safe continuation and human visibility.
  - **Out-of-band (inside a leaf turn):** stateless, side-effect-free information foraging (e.g., running `python -c` AST/grep queries in a `:ro` container or calling a stateless read-only sub-query helper over large files so raw dumps never bloat the orchestrating context).

---

## Core Design: One Recursive `Slice` Protocol

Instead of bolting separate static planning and execution pipelines together, every node in the work tree is an enactment of the **same small, acyclic Charter protocol**, keyed by `(sliceId, round)` (e.g., `T-1.s0.r1`, `T-1.s1.r1`, `T-1.s1.1.r1`) and mediated across enactments by a deterministic `Service` actor (`Coordinator` / `Workshop`).

### Node Lifecycle (Base Case vs. Recursive Fan-Out + Reduce)

```mermaid
flowchart TD
    Open["Service -> Node: AssignSlice(sliceId, depth, baseCommit, goal, files, checkCmd)"]
    Decide{"Node decides\n(bounded by depth < max_depth)"}
    Base["Base Case: Implement\n(6-12 steps, LID leaf)"]
    FanOut["Recursive Case: Decompose\n(DAG of child slices with dependsOn)"]
    RunLeaf["Service commits leaf + runs checkCmd"]
    RunDAG["Service schedules ready children\n(parallel worktrees if disjoint files)\nmerges completed siblings onto slice branch"]
    ChildDone["Service -> Parent: ChildrenDone\n(compact child summaries + combined diff + check)"]
    Reduce{"Parent Reduce\n(acts as local reviewer + seam gate)"}
    Seal["SealSlice -> SliceSealed\n(fuse sub-tree commit to parent)"]
    Repair["RepairSlice(fix, files, checkCmd)\n(Service runs surgical repair leaf,\nopens fresh reduce round r+1)"]
    Fail["FailSlice(reason)\n(surface blocker to parent / human lead)"]

    Open --> Decide
    Decide -->|"small / depth == max_depth"| Base --> RunLeaf --> Seal
    Decide -->|"complex & depth < max_depth"| FanOut --> RunDAG --> ChildDone --> Reduce
    Reduce -->|"checks & contract met"| Seal
    Reduce -->|"seam / edge-case bug\n(round < max_repairs)"| Repair --> ChildDone
    Reduce -->|"infeasible / contradiction"| Fail
```

### Protocol Moves & Roles

Every `Slice` enactment stays **finite, acyclic, `safe: True`, and `completes: proved`** in Charter:

1. **Dispatch:** `coordinator -> node.AssignSlice`
   - Inputs: `sliceId`, `parentId`, `taskId`, `depth`, `round`, `baseCommit`, `goal`, `targetFiles`, `checkCmd`, `priorContext` (optional repair/seam context).
2. **Branch A — Base Case (`Implement`):**
   - `node -> coordinator.Implemented { out summary; nil dag; }`
   - `coordinator` commits the slice worktree, runs `checkCmd` in an isolated container, and emits `SliceDone(commit, check, outcome="sealed" | "failed")`.
   - Forced automatically (via `PassBudgetCapability`-style depth guard) whenever `depth >= max_depth` or `total_slices >= max_slices`.
3. **Branch B — Recursive Case (`Decompose` → `ChildrenDone` → `Reduce`):**
   - `node -> coordinator.Decompose { out dag; nil summary; }`
     - `dag` is a small structured list of child specs: `{id, goal, targetFiles, checkCmd, contract, dependsOn: [...]}`.
     - Including an explicit `contract` (exact function/type signatures, field names, or invariants) prevents parallel siblings from guessing incompatible interfaces.
   - `coordinator` validates the DAG (acyclic, within `max_slices` and `max_depth`), spawns child `Slice` enactments as their `dependsOn` reach `sealed`, fuses sibling commits onto the parent slice's branch, runs the parent's combined `checkCmd`, and sends:
     - `coordinator -> reducer.ChildrenDone { in dag; out childResults; out combinedCommit; out combinedCheck; }`
   - **Reduce = Local Reviewer + Seam Gate** (fresh context seeing *only* the original sub-goal, contract, compact `childResults`, combined diff, and `combinedCheck` — never the children's internal tool traces):
     - `reducer -> coordinator.SealSlice { out summary; nil repair; nil failReason; }` → `coordinator` emits `SliceSealed(commit, outcome="sealed")` and fuses the sub-tree into its parent.
     - `reducer -> coordinator.RepairSlice { out repair; nil summary; nil failReason; }` → `coordinator` emits `SliceRepaired(outcome="repairing")` if `round < max_repairs`, dispatches a single surgical leaf repair slice against `combinedCommit`, and opens a fresh reduce enactment `(sliceId, round + 1)` (preserving Charter acyclicity and fresh-context LID!).
     - `reducer -> coordinator.FailSlice { out failReason; nil summary; nil repair; }` → `coordinator` emits `SliceFailed(outcome="failed")` so the parent can replan or escalate to the human lead.

---

## Experimental Matrix (A/B Testable on the Same Protocol)

Because up-front static decomposition and dynamic recursive unrolling are **configurations of the exact same protocol**, Kindling's Meta-Harness / eval runner can compare them directly on the frozen benchmark corpus:

| Mode | Configuration | Behaviour |
| --- | --- | --- |
| **Flat baseline** | `max_depth = 0` | Single-level worker (current `Work` protocol). |
| **Up-front DAG Decomposer** | `max_depth = 1`, root always decomposes | Root (`depth=0`) produces one DAG of leaf slices (`depth=1`); leaves execute in 6–12 steps; root Reduce acts as final reviewer + seam repair gate. Eliminates repeated full-repo `specifier` passes. |
| **Dynamic Recursive Fan-Out/Reduce** | `max_depth = 2..3`, nodes choose `Implement` vs `Decompose` | Root decomposes coarsely (or attempts directly); any child that discovers hidden complexity in its target files can unroll one level deeper within the depth/slice budget, reducing locally before returning upward. |

---

## Git & Concurrency Semantics

- **Parent branch isolation:** each non-leaf slice owns a git branch `kindling/<task>/<sliceId>` rooted at its parent's `baseCommit`.
- **Parallel siblings:** when `S1` and `S2` have disjoint `targetFiles` and no dependency edge, `Coordinator` runs them concurrently in separate git worktrees branched from `baseCommit`, then merges both into the parent's slice branch (reusing `Integrator`'s deterministic merge + conflict-check machinery) before launching any dependent `S3` (`dependsOn: [S1, S2]`).
- **Sequential edges (`dependsOn`):** `S3` branches directly from the fused commit containing `[S1, S2]` (e.g., `core implementation → tests → docs`), keeping each stage a tiny, clean LID leaf.
- **Root (`depth = 0`) unification:** at `depth = 0`, `Reduce` *is* the task-level review gate checking all `AcceptanceCriterion` entities (`test | command | rubric | hitl`) before handing the sealed branch to `Integrate`.

---

## Open Design Questions to Resolve Before Implementing
1. **Contract pinning vs. over-specification:** How much interface detail should `Decompose.contract` pin so sibling slices stay compatible without turning the decomposer into a slow monolithic coder?
2. **Reduce role identity:** Should `reducer` be the same model/role as the parent node (read-only + optional tiny glue edit, or strictly read-only delegating any edit to `RepairSlice`)? Strictly read-only `Reduce` + surgical `RepairSlice` preserves strict RBAC separation and matches `Work/reviewer`.
3. **Failure propagation:** When a child hits `FailSlice`, should the parent automatically get one `Replan` chance (spawning a revised DAG) before escalating `FailSlice` upward?
4. **Budget accounting:** Cap both `max_depth` (e.g. `2`), `max_slices` per task (e.g. `8`), and `max_repairs` per node (e.g. `2`) in `WorkshopConfig` so runaway recursion is structurally impossible.
