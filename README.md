# Kindling

An autonomous software factory built on [Charter](https://github.com/richardhundt/charter), [Tinderbox](https://github.com/richardhundt/tinderbox), and [Firebox](https://github.com/richardhundt/firebox).

Kindling turns project goals and issues into tested, reviewed, and merged code through formally verified multi-agent protocols—with every worker command isolated in a networkless Docker container, every reviewer restricted to read-only git tools, and every transition recorded on an append-only log.

![Kindling operator console showing the task board, live health strip, and protocol review drawer](docs/assets/kindling-board.png)

- **Formally verified workflow protocols:** Four [Charter](https://github.com/richardhundt/charter) protocols (`Plan`, `Triage`, `Work`, and `Integrate`) enforce task planning, calibrated policy banding, multi-pass worker ↔ reviewer loops, and batched merge-train conflict resolution. Any role can be played by an LLM agent, a decision model, a Python function, or a human with no code changes.
- **Fail-closed container sandboxing:** Every worker pass and project test check executes inside an ephemeral Docker container with `--network none`, a read-only root filesystem, memory/PID/CPU caps, dropped Linux capabilities, and bind mounts limited to the task's git worktree. Reviewers receive read-only git plumbing MCP tools and zero shell access.
- **Batched merge train & conflict resolution:** Disjoint-file commits pack into speculative merge batches verified in containers, with automatic semantic bisection on failure. Single-task merge conflicts route to an autonomous conflict resolver (`Integrate/resolver`) behind a mandatory review gate (`Integrate/reviewer`).
- **Bundled Web UI, CLI & GitHub/Forgejo sync:** Ships with a Web Awesome dark-foundry console served directly from Kindling's HTTP server (no separate Vite server required in production), a `kindling` operator CLI, real inference endpoint health probes, and optional grant-enforced GitHub and Forgejo issue intake and PR publishing.
- **Self-contained YAML deployment:** No external database cluster or message broker—state lives in SQLite files under `.data/`, composed via [Firebox](https://github.com/richardhundt/firebox) with zero-flag local patch overlays (`kindling.patch.yml`).

## Quickstart

Requires **Python 3.13+**, **Docker** (for sandboxed worker execution and test checks), and **Node/pnpm** (to build the bundled Web UI once). `firebox`, `charter-protocol`, and `tinderbox-runtime` install directly from PyPI.

```bash
python3.13 -m venv .venv
.venv/bin/pip install -e .

# Build the bundled Web UI (served directly by Kindling at http://127.0.0.1:8765)
cd ui && pnpm install && pnpm run build && cd ..

# Once: create the knowledge base, protocol grants, and default principals
# (keys are written to .data/keys/<name>, never printed)
./setup.sh

# Configure machine-local model endpoints, repositories, and optional GitHub/Forgejo
cp kindling.patch.example.yml kindling.patch.yml

# Validate the composed deployment plan, then launch
.venv/bin/python -m firebox plan kindling.yml --strict
.venv/bin/python -m firebox run kindling.yml
```

Open **http://127.0.0.1:8765** in your browser (OpenAPI docs at `/docs`) and sign in as `olga`, `rita`, or `oscar` using their key from `.data/keys/<name>`. Select **All my roles (*)** to operate across every role bound to your principal without role-switching.

### Offline mode (no model endpoints)

Run the deterministic function-backed deployment to test workflows locally without inference servers:

```bash
.venv/bin/python -m firebox run tinderbox.yml
```

### UI development mode (Vite HMR)

Keep Vite's hot-reload dev server for frontend work (`cors` is preconfigured for `http://localhost:5188`):

```bash
cd ui && pnpm exec vite
```

## How the factory works

Every task moves through four verified Charter protocols coordinated over Tinderbox's append-only log and projected into the knowledge base by `bridge`:

```mermaid
flowchart LR
    Plan["Plan<br/>Goal → Task proposals"] --> Triage["Triage<br/>Classify → Policy band"]
    Triage -->|auto / approved| Work["Work<br/>Workshop ↔ Worker ↔ Reviewer"]
    Triage -->|escalated| Human["Lead Decision<br/>Proceed / Defer / Drop"]
    Human -->|proceed| Work
    Work -->|clean merge| Done["Merged & PR Published"]
    Work -->|conflict| Integrate["Integrate<br/>Merge train → Resolver → Reviewer"]
    Integrate --> Done
```

| Protocol | Charter | Roles | What it guarantees |
|---|---|---|---|
| **Plan** | [plan.charter](protocols/plan.charter) | `lead`, `planner` | Decomposes a project goal into component-linked tasks one proposal at a time until finished; accepted proposals materialize in the KB via `bridge`. |
| **Triage** | [triage.charter](protocols/triage.charter) | `lead`, `classifier`, `policy` | Classifies `kind`, `priority`, `risk`, `actionable`, and calibrated `confidence` via `/v1/systemone` (or deterministic fallback); `Policy` auto-proceeds low-risk high-confidence tasks or escalates to a human lead in-band. |
| **Work** | [work.charter](protocols/work.charter) | `lead`, `workshop`, `worker`, `reviewer` | Single-pass protocol (`passId = <taskId>.p<attempt>`) with configurable pass budget (`passes: 3`). `Workshop` prepares the git worktree, commits each patch, runs the containerized check, and either merges on `Take`, opens the next pass with `priorFix` on `Return`, or tears down on `Drop`. |
| **Integrate** | [integrate.charter](protocols/integrate.charter) | `lead`, `coordinator`, `resolver`, `reviewer` | Packs disjoint-file commits into speculative merge batches, runs containerized checks, bisects semantic failures, and routes single-task conflicts to `Integrate/resolver` + `Integrate/reviewer` with conflict-marker guards before landing on the target branch. |

## Operator CLI

The `kindling` command (`python -m kindling`) drives the running factory from the terminal and automatically resolves keys from `.data/keys/<principal>`:

```bash
# Deployment health, inference probes, and projects
.venv/bin/kindling status --as oscar
.venv/bin/kindling models --probe --as oscar
.venv/bin/kindling projects --as olga

# Task lifecycle
.venv/bin/kindling tasks --as olga
.venv/bin/kindling create ledger LDG-7 "Add CSV export" --brief "..." --as olga
.venv/bin/kindling triage LDG-7 --as olga
.venv/bin/kindling assign LDG-7 --as olga

# Batched merge queue & optional GitHub / Forgejo sync
.venv/bin/kindling queue --as olga
.venv/bin/kindling flush --as olga
.venv/bin/kindling sync --as olga
.venv/bin/kindling pr LDG-7 --as olga
```

## Security & isolation

Kindling is designed so autonomous agents cannot damage the host, exfiltrate data, or bypass review:

| Boundary | Enforcement |
|---|---|
| **Worker execution (`kindling.sandbox`)** | Ephemeral Docker containers per turn with `--network none`, `--read-only`, memory-only 128 MB `/tmp`, `--memory 1g --memory-swap 1g`, `--pids-limit 256`, `--cpus 2`, `--cap-drop ALL`, `--security-opt no-new-privileges`, non-root host UID/GID, `--pull never`, and concurrency capped by `containers`. |
| **Filesystem & git scope (`kindling.shell`)** | Only the task's git worktree (read-write, `.git` pointer read-only) and target repository (read-only) are bind-mounted. Path traversal and escaping symlinks are refused. Fails closed if Docker or the configured image is unavailable. |
| **Read-only review (`kindling.review`)** | `Work/reviewer` and `Integrate/reviewer` receive six read-only git plumbing MCP tools (`review_diff`, `review_list_files`, `review_read_file`, `review_grep`, `review_log`, `review_check`) pinned to the task's branch—zero write tools, zero shell, zero containers. |
| **Role-scoped RBAC (`tinderbox.gate`)** | Every HTTP route, SSE stream, and KB query enforces explicit `noun:verb` grants. Multi-role sessions (`scope="*"`) compute the strict union of bound role grants while verifying protocol message attribution against the declared sender role. |
| **Host-side git forge (`kindling.forge`)** | GitHub and Forgejo tokens live only on the host (`token_file` or `token_env`), never inside worker containers or YAML, and are never sent across different hosts. Outbound actions require explicit per-project `grants` (`labels`, `comment`, `push`, `pr`). |

## Configuration, principals & operations

### Deployment files

| File | Purpose |
|---|---|
| [kindling.yml](kindling.yml) | Full autonomous deployment (LLM worker/planner/reviewer/resolver/integration-reviewer, `/v1/systemone` triage classifier, shared MCP toolsets, HTTP/SSE, bundled UI, health probes, supervisor). |
| [kindling.patch.example.yml](kindling.patch.example.yml) | Public template for machine-local `kindling.patch.yml` (gitignored, auto-loaded by Firebox beside `kindling.yml`). |
| [tinderbox.yml](tinderbox.yml) | Deterministic offline deployment using Python function actors (used by the automated test suite). |

### Principals & creating a superuser

`./setup.sh` creates three default principals under `.data/keys/`:

| Principal | Bound roles |
|---|---|
| `olga` | `Work/lead`, `Plan/lead`, `Triage/lead`, `Integrate/lead` |
| `rita` | `Work/reviewer`, `Integrate/reviewer` |
| `oscar` | `operator` |

To create your own principal bound to every human role with an interactive password:

```bash
.venv/bin/python -m tinderbox.service add .data/kb admin --password
for role in operator Work/lead Plan/lead Triage/lead Integrate/lead Work/reviewer Integrate/reviewer; do
  .venv/bin/python -m tinderbox.service bind .data/kb admin "$role"
done
```

### Live reloads & reset

- **Hot reload config:** Edit `kindling.yml` or `kindling.patch.yml` and send `kill -HUP <pid>` to apply minimal-diff plugin updates without dropping the server.
- **Import project architecture:** `.venv/bin/python -m kindling.makeup path/to/primitives.yaml --project myproj --name MyProj --key .data/keys/oscar`.
- **Clean reset:** Stop the deployment and delete `.data/`, then re-run `./setup.sh`.

## Architecture & repository layout

| Path | Responsibility |
|---|---|
| `protocols/` | Verified Charter sources (`plan`, `triage`, `work`, `integrate`) and compiled `.protocol.json` documents. |
| `src/kindling/workshop.py`, `workspace.py`, `sandbox.py` | `Work/workshop` service actor, git worktree lifecycle, containerized check runner, and Docker sandbox confinement. |
| `src/kindling/shell.py`, `review.py` | Confined workspace/Docker MCP server (`ShellMcp`) and read-only git review MCP server (`ReviewMcp`). |
| `src/kindling/triage.py` | `Triage/policy` banding plugin (with optional `auto_assign`) and deterministic offline classifier fallback. |
| `src/kindling/integrate.py` | `Integrate/coordinator` batched merge train, semantic bisector, conflict-marker guard, and KB outcome sync. |
| `src/kindling/forge.py` | Host-side GitHub & Forgejo adapters (`GitHubClient`, `ForgejoClient`) and `ForgeSync` plugin (issue intake, drift detection, PR/comment/label publishing). |
| `src/kindling/health.py`, `parts.py`, `ui.py` | Inference endpoint health probes, Firebox plugin status/SSE inspector, and bundled static UI server. |
| `src/kindling/cli.py`, `makeup.py` | Operator Typer CLI (`kindling`) and architecture makeup importer. |
| `prompts/` | Jinja prompt templates for `worker`, `planner`, `reviewer`, `triage`, `resolver`, and `integrate-reviewer`. |
| `ui/` | Lit + TypeScript + Web Awesome dark-foundry operator console (`pnpm run build` outputs to `ui/dist/`). |
| `docs/` | Iteration design records (`iteration-1.md`–`iteration-14.md`) and Tinderbox dogfooding friction log (`docs/friction/`). |

## Development & tests

```bash
.venv/bin/pip install -e ".[test]"

# Stop any running deployment on port 8765 before running integration tests
PYDANTIC_AI_NO_BANNER=1 .venv/bin/python -m pytest -q tests

# Type-check and rebuild the bundled Web UI
cd ui && pnpm run build
```

Recompile a protocol after editing its `.charter` source (verified by `tests/test_protocol.py`):

```bash
.venv/bin/python -m tinderbox.runtime compile protocols/work.charter
```

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE) for the full text.
