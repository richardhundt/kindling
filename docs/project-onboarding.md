# Dynamic Project Onboarding & Agent-Assisted `primitives.yaml` Bootstrapping

## Motivation

Today, adding a project in the **Projects** tab of the Web UI only creates a bare `{ project_id, name }` entity in the Knowledge Base. Connecting that project to a GitHub or Forgejo repository, a local git checkout, mechanical check commands, and a polyglot container image currently requires hand-editing `kindling.yml` / `kindling.patch.yml` and restarting or reloading Firebox.

At the same time, credentials (Forgejo/GitHub tokens) and host filesystem paths are a **trust boundary**: agents must never be able to point host plugins at arbitrary paths or exfiltrate tokens.

This spec defines an **`operator`-gated project onboarding flow** that keeps credentials strictly host-side while letting an operator add and wire up a new repository end-to-end from the UI or CLI — including optional **agent-assisted exploration** to generate a repo's initial `primitives.yaml` when none exists yet.

---

## Security & Trust Boundary

1. **Named Forge Profiles Stay Host-Side (`kindling.yml`):**
   - Instead of pasting API tokens into the browser, `kindling.yml` defines named provider profiles under `forge`:
     ```yaml
     - id: forge
       name: kindling.forge:ForgeSync
       config:
         profiles:
           forgejo-local:
             provider: forgejo
             url: https://git.example.org
             token_file: .data/keys/forge
           github:
             provider: github
             token_env: GITHUB_TOKEN
         checkouts_dir: .data/checkouts
     ```
   - `GET /forge/profiles` exposes only safe profile metadata (`id`, `provider`, `url`, `configured: true/false`) — **never** tokens or token paths.
2. **Managed Checkouts & Explicit Allowlists:**
   - Onboarding is strictly gated to the `operator` role (not agent roles like `Work/worker` or `Slice/specifier`).
   - Either the operator picks **Auto-clone** (cloned safely inside `checkouts_dir/<project_id>` with path-traversal checks) or supplies an existing local `checkout` path validated against an optional `allowed_checkout_roots` list in `WorkshopConfig`.
3. **Mechanical Checks & Container Images:**
   - `check`, `scoped_check`, `fast_check`, and `image` are operator-configured fields on the onboarded repository (never agent-editable), preserving the mechanical-gate invariant.

---

## Backend Design

### 1. Persistent Dynamic Project Registry
Maintain a host-side JSON/YAML registry file (e.g., `.data/projects.json`) loaded at startup by both `Workshop` and `ForgeSync` and merged with static `kindling.yml` definitions (static config wins on conflict or is marked `managed: "config"` vs `managed: "dynamic"`).

Each dynamic project record stores:

```json
{
  "project_id": "kindling",
  "name": "Kindling",
  "forge": {
    "profile": "github",
    "repo": "owner/kindling",
    "branch": "main",
    "remote": "origin",
    "grants": ["labels", "comment", "push", "pr"],
    "auto_triage": true,
    "pr_on": "merged"
  },
  "repository": {
    "checkout": "/path/to/checkouts/kindling",
    "image": "kindling-python:3.13",
    "check": "pytest -q",
    "scoped_check": "pytest -q {test_files}",
    "fast_check": null,
    "setup": null
  },
  "makeup": {
    "path": "primitives.yaml",
    "last_synced_sha": null
  }
}
```

### 2. Operator HTTP Endpoints
Exposed by a small `OnboardingRoutes` (or extended `ForgeRoutes` + `Workshop` service interface), strictly requiring `operator` role:

| Endpoint | Purpose |
| --- | --- |
| `GET /forge/profiles` | List configured host-side Forgejo/GitHub provider profiles (safe metadata only) + available container images from `Workshop` / `Containers`. |
| `POST /projects/onboard` | Validate inputs, optionally clone the remote repository (using the selected profile's credentials if private), persist the dynamic project record, hot-register it into `Workshop` and `ForgeSync`, upsert the KB `Project` entity (`forge_url`, `forge_repo`, `branch`, `grants`, `checkout`), and run `kindling.makeup` if `primitives.yaml` exists. |
| `PATCH /projects/{project_id}/config` | Update mutable operator settings (`branch`, `grants`, `check`, `scoped_check`, `image`, `auto_triage`, `pr_on`) live and refresh the KB `Project` entity. |
| `DELETE /projects/{project_id}/onboard` | Unregister a dynamically onboarded project from `Workshop` and `ForgeSync` (does not delete local git checkouts on disk unless explicitly requested). |
| `POST /projects/{project_id}/bootstrap-makeup` | Kick off agent-assisted `primitives.yaml` exploration for a project that lacks one (see below). |

### 3. Live Hot-Registration (No Restart Required)
- `Workshop` adds `register_repository(project_id, repo_config)` / `unregister_repository(project_id)` updating its in-memory `repositories` map safely.
- `ForgeSync` adds `register_project(project_id, forge_project_config)` / `unregister_project(project_id)` so `GET /forge/projects`, `POST /forge/sync`, and `POST /forge/pr/{task}` work immediately without restarting Firebox.

---

## Web UI: Upgraded "Add Project" Drawer (`Projects` Tab)

Replace the single-field inline project input in `ui/src/app.ts` with a structured `<wa-drawer class="detail-drawer" label="Onboard project">` (visible to `operator`):

1. **Identity:**
   - `Project name` (e.g. `Kindling`) and auto-slugged `Project ID` (e.g. `kindling`, editable).
2. **Forge Connection:**
   - `Forge profile` `<wa-select>`: `None (local only)` or any profile from `GET /forge/profiles` (e.g. `forgejo-local (Forgejo · https://...)`, `github (GitHub)`).
   - When a profile is selected:
     - `Repository` (`owner/name`, validated client-side and server-side).
     - `Base branch` (default `main`).
     - `Grants` checkboxes/switches (`labels`, `comment`, `push`, `pr`).
     - `Auto-triage imported issues` `<wa-switch>` + `PR trigger` `<wa-select>` (`merged | sealed | manual`).
3. **Workspace & Execution Environment:**
   - `Checkout source`: toggle between **Auto-clone from forge** and **Existing local path** (`checkout`).
   - `Container image`: `<wa-select>` of detected local polyglot images (`kindling-python:3.13`, `kindling-rust:1.86`, `kindling-ts:22`, or custom image string).
   - `Mechanical check` (`check`), optional diff-scoped `Scoped check` (`scoped_check`), and optional `Fast leaf check` (`fast_check`).
4. **Architecture Map (`primitives.yaml`):**
   - Checkbox: **Auto-import `primitives.yaml` if present; otherwise kick off agent-assisted map discovery** (default checked).
   - After submission, show immediate feedback:
     - *"Onboarded `kindling`, synced 14 components from `primitives.yaml`."* — OR
     - *"Onboarded `kindling`. No `primitives.yaml` found — started architecture discovery run."*

---

## Agent-Assisted `primitives.yaml` Bootstrapping

When a newly onboarded repository has no `primitives.yaml` (or an operator clicks **Discover architecture** on the **Architecture** / **Projects** page), Kindling can bootstrap one safely without letting agents silently mutate `main`:

### Bounded Exploration Workflow (`Onboard/mapper`)
1. **Isolated Read-Only Sandbox:**
   - Mount the project's base branch read-only (`--network none --read-only`) with `shell_ls`, `shell_find`, `shell_grep`, `shell_read_file`.
   - Give the mapper a tight budget (e.g., max 20 tool requests) and a dedicated skill (`harness/skills/map-primitives/SKILL.md`).
2. **Discovery Prompt & Heuristic Checklist:**
   - Inspect top-level directory layout, package manifests (`pyproject.toml`, `Cargo.toml`, `package.json`, `go.mod`), test configuration, and existing docs/ADRs (`README.md`, `docs/`, `adr/`, `decisions/`).
   - Group the repository into **5–25 coarse primitives** (preferring directory roots over individual files), inferring:
     - `groups` (`id`, `name`)
     - `primitives[].{id, group, name, summary, code, test_cmd, invariants, docs, adrs}`
   - Explicitly forbid copying interactive-chat guidelines (e.g., "ask a human before editing") into `invariants` or `summary`.
3. **Mechanical Self-Check Before Proposing:**
   - Run `kindling makeup check` deterministically against the draft YAML and the checkout (verifying every `code`, `docs`, and `adrs` path exists and schema is valid).
   - Allow up to 2 repair turns if `kindling makeup check` reports missing paths or invalid schema.
4. **Human-in-the-Loop Landing (Never Silent Auto-Push):**
   - Present the validated draft `primitives.yaml` (and a preview of the `Component` / `Document` / `Section` graph it will produce) in the **Architecture** or **Projects** UI drawer with three explicit operator actions:
     1. **Open PR to repository** (creates branch `kindling/primitives-map`, commits `primitives.yaml`, pushes and opens a PR via `ForgeSync`, and imports it into the KB).
     2. **Import to KB only** (imports the draft into the KB immediately without touching the repo — useful for third-party or read-only repos).
     3. **Edit YAML / Discard** (let the operator tweak groupings or ownership roots inline, re-run `kindling makeup check`, then apply).

---

## Implementation Sequence

1. **Forge profiles & dynamic registry:**
   - Add `profiles` and `checkouts_dir` to `ForgeConfig` (`src/kindling/forge.py`) while keeping existing single-provider config 100% backward compatible.
   - Add `register_repository` / `register_project` live methods + `.data/projects.json` persistence.
2. **Onboarding endpoints & CLI:**
   - Implement `GET /forge/profiles`, `POST /projects/onboard`, `PATCH /projects/{id}/config`, `DELETE /projects/{id}/onboard`, and `kindling onboard ...` CLI wrapper.
3. **Projects UI upgrade:**
   - Replace the inline name-only `Add project` box in `ui/src/app.ts` with the full onboarding `<wa-drawer>`, plus an **Edit config** action on existing dynamic projects.
4. **Agent-assisted `primitives.yaml` mapper:**
   - Add `harness/skills/map-primitives/SKILL.md`, `kindling makeup check`, and `POST /projects/{id}/bootstrap-makeup` producing a reviewable draft with **Open PR** / **Import to KB** actions.
