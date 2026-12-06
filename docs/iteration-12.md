# Iteration 12: Forgejo Integration

## Goal

Connect Kindling to a Forgejo instance (`forge.example.yml`, composable host-side plugin `kindling.forge:ForgeSync`) without loosening worker container isolation (`--network none`) or reviewer read-only boundaries:
1. **Ontology (`ontology.json`):** extend `Project` with `forge_url`, `forge_repo`, `branch`, `grants`, and `checkout`, and extend `Task` with `external_ref` (`owner/name#N`), `issue_url`, `pr_number`, and `pr_url`.
2. **Forgejo REST client (`src/kindling/forge.py:ForgeClient`):** thin async `httpx` client for `/api/v1` (open issues excluding PRs, open pulls, create pull, create issue comment, label resolution/attachment). Tokens resolve strictly from `token_env` or `token_file`—never stored in YAML and never logged.
3. **Host-side `ForgeSync` plugin (`kindling.forge:ForgeSync`):**
   - Registers configured Forgejo projects into the KB on startup and reuses `WorkshopInfo` local repository checkouts automatically.
   - **Idempotent issue intake (`POST /forge/sync`, optional `poll_interval`):** imports open issues into `Task` entities linked via `of_project` and `external_ref`, optionally submits them straight to `Triage`, skips already-imported issues, and reports drift when an issue closes on Forgejo without closing the task.
   - **Grant-enforced PR & comment publishing (`DispatchFinished` on `Work/workshop` + `POST /forge/pr/{task_id}`):** respects per-project `grants` (`labels`, `comment`, `push`, `pr`), pushes `kindling/<task>` to the configured git remote, idempotently opens/reuses a Forgejo PR linking `Closes #N`, records `pr_number`/`pr_url` on `Task`, comments on the issue, and attaches matching `kind`/`priority` labels.
   - **Scoped HTTP surface (`forge.sync:read` / `forge.sync:write`):** `GET /forge/projects`, `POST /forge/sync`, `POST /forge/pr/{task_id}`.

## Done means

- [x] `ontology.json` updated with `Project` forge metadata and `Task` external issue / PR fields; `setup.sh` grants `forge` service role and `forge.sync:read`/`write` to `Work/lead` and `operator`.
- [x] `src/kindling/forge.py` + `forge.example.yml` implemented with zero `pyright` errors and zero secrets in YAML or logs.
- [x] `tests/test_forge.py` verifies config & token validation, scope enforcement (`403` for reviewer), idempotent issue intake + PR filtering + drift detection + auto-`Triage`, full end-to-end issue → `Triage(auto)` → `Policy(auto_assign)` → `Work` → `Take` → `Merged` → automatic `git push` to a real bare git remote + Forgejo PR #1 (`Closes #7`) + issue comment + matching labels, idempotent repeat `POST /forge/pr/{task}`, and `403 ForgeGrantError` when `push` is not granted.
- [x] Full Kindling test suite passes, `pyright` is clean, and zero leftover test containers remain.
