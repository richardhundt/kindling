# Kindling

A software factory built on [Tinderbox](https://github.com/richardhundt/tinderbox): tasks as a dependency graph, taken from assignment to an outcome by protocols, with agents, functions and people at the roles.

**Since iteration 4 was built, the same day:** Tinderbox's runtime takes an actor at any time, and an actor's fault is its own part's. So a broken worker now fails the part `worker` alone, the supervisor restarts that part alone, and the operator corrects the worker's entry and nothing else. Claude changed `tests/test_parts.py` and this file to say so; what the status below says of `runtime` is how it was when the builder ran it.

**Status, 2026-12-06, iteration 13:** built on iteration 12 ([docs/iteration-13.md](docs/iteration-13.md)): added inference endpoint health monitoring (`src/kindling/health.py:InferenceHealth`, mounted in `tinderbox.yml`, routes `GET /health/models` and `POST /health/models/probe` guarded by `health.models:read`/`write`) that auto-discovers mounted `AgentRole`/`DecisionRole` endpoints, runs lightweight real chat & `/v1/systemone` probes (classifying HTTP and wrapped-200 errors), and tracks live `DispatchFinished` failures so a passing probe never clears a real actor refusal; and added the Typer operator CLI (`src/kindling/cli.py`, `kindling` / `python -m kindling`: `status`, `models`, `projects`, `tasks`, `ready`, `show`, `create`, `dep add`, `triage`, `assign`, `sync`, `pr`).

**Before, iteration 12:** built on iteration 11 ([docs/iteration-12.md](docs/iteration-12.md)): added host-side Forgejo integration (`src/kindling/forge.py`, `forge.example.yml`) with `ForgeClient` (`/api/v1` issues, pulls, comments, labels; token from `token_env` or `token_file`, never in YAML or logs) and `ForgeSync` plugin (`GET /forge/projects`, `POST /forge/sync`, `POST /forge/pr/{task_id}` guarded by `forge.sync:read`/`write`). Reconciles open Forgejo issues idempotently into `Task` entities (`external_ref`, `issue_url`) + optional `auto_triage`, detects issue drift without closing tasks, and automatically pushes `kindling/<task>` and opens/reuses a Forgejo PR (`Closes #N`, issue comment, matching `kind`/`priority` labels) on `Merged` (or `Sealed`), enforcing explicit per-project `grants` (`labels`, `comment`, `push`, `pr`) while keeping worker containers `--network none` and reviewer tools read-only.

**Before, iteration 11:** built on iteration 10 ([docs/iteration-11.md](docs/iteration-11.md)): added the verified `Triage` protocol (`protocols/triage.charter`, `protocols/triage.protocol.json`, `safe: true` by `transfer`, `completes: proved` by `one enactment`), discrete ontology enumerations (`TaskKind`, `Priority`, `Risk`, `TriageBand`, `TriageDecision`) shared directly between the KnowledgeBase schema and `DecisionActor` plus numeric `Task.confidence`, `src/kindling/triage.py` (`classifier` deterministic offline fallback + configurable `Policy(RoleActor[PolicyConfig])` service plugin with YAML `min_confidence` & risk/priority/kind banding rules and optional crash-safe `auto_assign: true` handoff into `Work` pass 1), composable `triage-decision.yml` patch + `prompts/triage/{state,value}.jinja` wiring Tinderbox's stock `decision` plugin (`confidence: confidence`, closing friction [038](docs/friction/038-decision-actor-discards-probabilities-and-parks-deterministic-low-confidence.md)) over `/v1/systemone`, `Triage` bridge mappings, `Triage/lead` grants bound to `olga`, and 1-click role switching via `PATCH /session` in `ui/src/app.ts`.

**Before, iteration 10:** built on iteration 9 ([docs/iteration-10.md](docs/iteration-10.md)): added a read-only Git review MCP server (`src/kindling/review.py`, `python -m kindling.review`) and composable agent reviewer patch (`reviewer-agent.yml`, `prompts/reviewer/{instructions,work}.jinja`, optional commented block in `model.example.yml`). `kindling.review:ReviewMcp(McpTools[ReviewMcpConfig])` subclasses Tinderbox's generic `McpTools[C]` with `needs = (Toolsets, WorkshopInfo)` and overrides `env(ctx)` to inject `KINDLING_WORKSPACES` cleanly with zero YAML duplication and zero workarounds. The server exposes six read-only tools (`review_diff`, `review_list_files`, `review_read_file`, `review_grep`, `review_log`, `review_check`) over git plumbing against a validated commit SHA on the task's branch—zero write tools, zero shell, zero containers—refusing foreign branch commits, flag-like strings, escaping/absolute/`.git` paths, and non-`Work` turns while leaving repository and worktree untouched. `tests/test_review.py` verifies direct confinement, truncation, `firebox plan` composition, a full autonomous 2-pass Worker ↔ Agent Reviewer loop with real Docker containers and a real project check (`Patch` with bug → check `failed` → `Return(fix)` → auto Pass 2 with `priorFix` → fix & check `passed` → `Take` → `--no-ff` merge → `outcome="done"`), pass-budget exhaustion (`passes: 2` → `not_done`), early `Drop` (`not_done`), and trajectories recording both `shell_*` and `review_*` calls. Full suite: 70 tests passed, pyright 0 errors, UI built cleanly (`tsc --noEmit && vite build`, not viewed in a browser), zero leftover test containers, no model called, no new friction.

**Before, iteration 9:** built on iteration 8 ([docs/iteration-9.md](docs/iteration-9.md)): replaced the unrolled three-pass `Work` protocol with a 12-message single-pass `Work` protocol keyed by `passId` (`<taskId>.p<attempt>`, verified `safe: true` and `completes: proved` under `one enactment`), with configurable `workshop.passes` (default 3). On `Return`, `Workshop` keeps the worktree and sends `Returned(outcome="fixes")` when `attempt < passes`, and automatically opens pass `attempt + 1` with `priorCommit` and `priorFix` via `DispatchFinished` (plus crash-safe recovery scanning open workspaces on `ctx.ready`); at `attempt >= passes` it removes the worktree and sends `Returned(outcome="not_done")`. `Drop` ends the worktree immediately on any pass with `Dropped(outcome="not_done")`. `ContainerNotStarted` now subclasses `tinderbox.host.TransientError`, `src/kindling/runtime.py` is deleted, and `tinderbox.yml` uses stock `name: runtime` (friction 035 closed). `Workshop` provides `WorkshopInfo(directory, docker, repositories)` and `kindling.shell:ShellMcp` subclasses `tinderbox.mcp.McpTools` to share `directory` and `docker` without YAML duplication and validate `run_limit < timeout` (friction 033 closed). The ontology, bridge facts, worker prompts, and Lit UI (`story.ts`, `board.ts`, `app.ts`) are updated to group passes by task; the UI built and type-checked cleanly (not viewed in a browser). Full suite: 64 tests passed, pyright 0 errors, no model called. New friction: [036](docs/friction/036-mcptools-is-not-generic-over-its-config-and-has-no-env-hook.md) and [037](docs/friction/037-dispatch-result-fields-and-mcptools-internals-read-from-source.md).

**Before, iteration 8:** built by Claude on iteration 7 ([docs/iteration-8.md](docs/iteration-8.md)): each ask that runs commands has a Docker container of its own, and Kindling limits how many exist at once; `sandbox-exec` and its profile are gone ("The containers", below). Before each ask of the worker, and each ask of the workshop that seals a patch of a project with a check, the workshop's listener of `Asking` takes one of `containers` slots (2 in `tinderbox.yml`), counted by Tinderbox's `Slots`, and starts the worker's container; `shell_run` runs each command in it with `docker exec`; at the ask's end the container is removed. Each container has a memory limit with no swap, a limit of processes and of processors, no network, the image's files read-only, `/tmp` in memory, the task's workspace and the project's repository mounted and nothing else of the host, no capability, and the deployment's own user. A container that Docker does not start fails the ask with `ContainerNotStarted`, which Kindling's subclass of the runtime plugin names as transient, so the turn is asked again and then parked. The six questions were answered first: each limit holds on this machine (`tests/test_container.py`); at a command's time limit every process of the container but its first is ended and the container stays (the first process does it on `SIGUSR1` with the shell's own `kill`, because `docker exec` cannot start in a container that is at its limit of processes); the listener can fail an ask as transient, through `ProtocolRuntime.policy`, a step that only its docstring names (034, 035; `tests/test_asks.py`); a file that a command writes belongs to the deployment's user on the host; a stop leaves no container, also with an ask that waits for a slot and one whose actor works past the grace, and a start removes what a kill left (`tests/test_asks.py`); a container starts in about 0.1 s and is removed in about 0.05 s. The builder asked no model, used only the images `python:3.13-slim` and `alpine:latest`, pulled none, and touched no container without its label. The page was not changed. What was found is in [docs/friction/](docs/friction/README.md), 034 and 035; 032 no longer applies, and 033 shrinks. Richard has not reviewed it.

**Before, iteration 7:** built by Claude on iteration 6 ([docs/iteration-7.md](docs/iteration-7.md)): the worker runs commands in its task's workspace, confined, and the workshop runs the project's check on each sealed patch. Kindling's MCP server has a tool `run` (`shell_run` to the model), which runs a shell command in the workspace of the task whose turn calls it, under macOS's `sandbox-exec` with a profile that `kindling.sandbox` builds for that workspace ("The sandbox", below), and gives the exit status and the end of the output. On a machine without `sandbox-exec` the server has no `run`, and nothing runs a command unconfined. A project's check is a command that the deployment names beside the project's repository; the workshop runs it when it seals a patch, in a worktree of its own at the sealed commit, in the same sandbox, with its own time limit, and `SealedN` carries `checkN`: `passed`, `failed` (a check ended at its limit too) or `none`. The reviewer sees the result beside the patch, and reads the output over `GET /workspaces/{task}/check?commit=`. `Work` compiles, and its verdict still says safe and `completes: proved`. The five questions were answered first, each by a test: each rule of the profile holds on this machine (macOS 26.6), and a rule given later wins over an earlier one (`tests/test_sandbox.py`); git reads the worktree with the repository read only once the profile also allows the metadata of the denied directories above it (032); every process of a command, one put in the background too, has ended when the tool returns; a call of `run` is in the turn's trajectory with its command and output (`tests/test_commands.py`). The builder asked no model, ran through the sandbox only commands that the tests wrote, and probed only targets that the tests made. The page was built and its types checked; it was not seen in a browser. What was found is in [docs/friction/](docs/friction/README.md), 032 and 033. Richard has not reviewed it.

**Before, iteration 6:** built by Claude on iteration 5 ([docs/iteration-6.md](docs/iteration-6.md)): the three effects of iteration 5's plugin that followed the log, the workspace, the commit of each patch and the merge of a take, are in the protocol `Work` now. A fourth role, `workshop`, of the role type `Service`, is acted by Kindling's own actor, `kindling.workshop:Workshop`, a subclass of Tinderbox's `RoleActor`, in the root file. The lead's `Assign` goes to the workshop with the project's id; the workshop makes the task's worktree and sends the worker `Ready` with the branch's name, or tells the lead `Unavailable` with the reason. Each `PatchN` of the worker goes to the workshop, which commits it and passes it on to the reviewer as `SealedN` with the commit's id. A take names that commit and goes to the workshop, which merges it and tells the lead `Merged` with the merge's commit, or `MergeFailed` with the reason; a `Drop` goes to it too, and it ends the workspace with `Dropped`. Every way `Work` ends binds `outcome`, and the verdict says that it completes. Before each ask of the worker the workshop puts the task's workspace back to its last commit, in the path of the ask (`Asking`). The plugin `kindling.workspaces`, its place in the log, its hold on the worker's asks and the grants of its role `workspaces` are gone; notes 024 and 026 are closed by it. The five questions were answered first: the engine holds the worker back by the input `workspace` of each patch and nothing else (charter's TPL-3, note 029); the compiler's verdict says `completes: proved`, and a test shows that it refutes a charter in which one ending does not bind `outcome`; a workshop's turn asked twice finds its worktree, its commit and its merge (a test of the actor on a host of the test's own); one plugin is the actor and adds the route (031); and `Service` is only a name to Tinderbox (030). `tests/test_workshop.py` runs the story with the shell's script at the worker and a repository that each test makes, a project with no repository, a take that conflicts, and an ask that fails after it wrote a file. The builder asked no model, and no git command reached a repository that it did not make. The page was built and its types checked; it was not seen in a browser. What was found is in [docs/friction/](docs/friction/README.md), 029 to 031. Richard has not reviewed it.

**Before, iteration 5:** built by Claude on iteration 4 ([docs/iteration-5.md](docs/iteration-5.md)): the worker's agent changes files in a workspace of its task. Kindling's MCP server, `kindling.shell`, lists, reads and writes the files of one task's workspace and shows what changed, and runs no command; Tinderbox's `mcp` plugin starts it and offers it to `Work/worker`, and the server finds the task in each call's `_meta`. A second plugin of Kindling's, `kindling.workspaces:Workspaces`, follows the log: a git worktree of the project's repository on the branch `kindling/<task>` at `Assign`, a commit at each patch, a merge into the project's branch at a take. The reviewer and the lead read the patch, the difference that git computes, over `GET /workspaces/{task}/patch` and on the task's page. Both are in `agent.yml`; the root file keeps the function at the worker. The five questions were answered first: each call carries its own task's keys (MCP-3); a plugin of the deployment's own can follow the log from its own place and be retried, but writes all of it itself (026); each MCP call is in the trajectory with its arguments and result; a turn asked again finds what the failed ask wrote (027); the tools are closed while the model decides (AGENT-6, and a test). The worker's ask waits for the workspaces, because the dispatcher does not (024). `tests/test_workspaces.py` runs it with a model of the tests and repositories that the tests make. Seen in a browser by the builder, as the reviewer, in a hand run with the shell's script at the worker and a repository under `.data/`: the task's page with the patch of two files and its added lines, the worker's run with each shell call, its arguments and result, and the closed write while it decided; "Take the patch", after which the repository's `main` had the merge commit `Take T-1` over `Patch1 of T-1`. After the take, the patch on the page did not say that the workspace had ended: the page reads it when it hears the take, and the plugin can end the workspace after that. "Read again" was not tried. That hand run did not end on an interrupt (028). Not seen in a browser: a patch sent back, the lead's page, the operator's consumers with `workspaces`. The builder asked no model, and no git command reached a repository that it did not make. What was awkward is in [docs/friction/](docs/friction/README.md), 023 to 028. Richard has not reviewed it.

**Before, iteration 4:** built by Claude on iteration 3 ([docs/iteration-4.md](docs/iteration-4.md)): Kindling's first plugin, `kindling.parts:Parts`, lists each part of the deployment with its class and its state, and a failed part's error, and streams each change, to the operator alone (`kindling.parts:read`); a `supervisor` entry restarts a failed part three times within a minute and then leaves it failed; the operator's page shows the parts and follows their changes. The five questions of the iteration were answered first, by the documents and by a hand run of the root file: a deployment's plugin guards its routes with a scope of its own; a broken function at a role fails the part `runtime`, not its own, and seven parts go down and come back with it (friction 019); the turn waits and is asked again, and is not parked; the routes of `Parts` stay, and the lead's reach the runtime that is mounted now; her session holds, and her page's stream of the log does not come back by itself (022). A correction of the worker's entry alone does not bring back the runtime that was given up: the operator changes the runtime's entry too (020). `tests/test_parts.py` runs steps 2 to 4 in one process. Seen in a browser by the builder, as the operator, with a hand run of the broken worker: the parts, the four failures and three restarts as they came, `runtime` failed with `WorkerBroken`, and after `SIGHUP` each part active again with no reload; the page's stream of the log stopped and came back on "Follow again". Not seen in a browser: the lead's page while the runtime is failed, two people at once. The builder asked no model. What was awkward is in [docs/friction/](docs/friction/README.md), 019 to 022. Richard has not reviewed it.

**Before, iteration 3:** built by Claude on iteration 2 ([docs/iteration-3.md](docs/iteration-3.md)): a second protocol, `Plan`, in which the lead asks for a plan of a goal and a planner proposes tasks one at a time, each a round with a `taskId` that the planner mints, until it finishes; a task exists because the lead accepted it, and the bridge makes it with its links to its project and its component; the planner is a function in the root file and an agent in `agent.yml`; the page has a plan's page and shows what an agent did in each turn, following an open run on the stream; the page's elements use Lit's decorators. The four questions of the iteration were answered first, on the host (`tests/test_plan_questions.py`): yes to each. The builder asked no model. Seen in a browser by the builder, with the scripted agents of the tests at both roles (no endpoint): the lead as `Plan/lead` asked for a plan, saw its two proposals and the finish, accepted one and declined the other, and read the planner's three runs; as `Work/lead` she opened the accepted task, assigned it, and the worker's run came to the open page from the stream; the reviewer read the same run. Not seen in a browser: a proposal about a component that is not there (the scripted agent proposes only what it read), a run that stays open for a while, the operator's page. Claude then checked the work (21 tests, pyright and the page's type check, nothing written outside `apps/kindling/`) and ran the deployment with both agents once by hand against a model. Over HTTP: a goal for Tinderbox; the planner read the knowledge base in ten tool calls and proposed one task after 165 seconds, with the id `TRAJ-14` of its own choosing, then finished in a second run; the accepted task was in the knowledge base with both links; the worker reported a patch of 4,876 characters after 240 seconds and the reviewer took it; nothing was parked and the bridge was level with the log. In a browser, as `Plan/lead`: a second goal, the planner's run followed on the open page as it grew, with no reload, and its first proposal arriving after about seven minutes while the planner went on to its next ask. Not seen in a browser by anyone: a proposal about a component that is not there, the operator's page, two people at once. A stop by interrupt with a stream open waited out the grace, as note 018 says. What was awkward is in [docs/friction/](docs/friction/README.md), 016 to 018. Richard has not reviewed it.

**Before, iteration 2:** ([docs/iteration-2.md](docs/iteration-2.md)) is built by Claude on iteration 1 ([docs/iteration-1.md](docs/iteration-1.md)): a project's makeup in the knowledge base, imported from a file; a task about a component; an agent at the worker, laid over the function by a named patch; the lead and the reviewer following every message of the log; a parked turn that the lead sees and the operator releases. The story runs as tests over HTTP, the agent with Pydantic AI's function model in place of an endpoint. The builder asked no model. Claude then ran the agent's deployment once by hand against a model, in a browser, one person after another: the lead read the makeup of Tinderbox (19 components, 16 documents, 197 sections), added a task about the kernel and assigned it; the agent read the knowledge base and reported a patch that names the document, its section and the rules it rests on; the reviewer sent it back as too long, the second patch did what she asked, and she took it; each message came to the page that was open with no reload; the operator's page showed no parked turn and the bridge level with the log. The two passes took 18 requests to the model, and the first ran to its limit of ten while it read. Not seen in a browser: two people signed in at once, a parked turn, a task that depends on another. Under the page's dev server the console has an error, `wa-icon` defined twice; the page works, and the built page did not show it for the builder. What was awkward is in [docs/friction/](docs/friction/README.md). Richard has not reviewed it.

## Run it

Requires **Python 3.13+**. Tinderbox (`tinderbox-runtime`), Charter (`charter-protocol`), and Firebox (`firebox`) are installed directly from PyPI.

```bash
python3.13 -m venv .venv
.venv/bin/pip install -e .

# Once: create the knowledge base, protocol grants, and default principals.
# Each key is written to .data/keys/<name>, and printed nowhere.
./setup.sh

# Start the full autonomous factory (Firebox auto-loads kindling.patch.yml):
cp kindling.patch.example.yml kindling.patch.yml   # fill in your models, repos, and optional Forgejo
.venv/bin/python -m firebox run kindling.yml

# Or run offline with deterministic function fallbacks (no model endpoints needed):
.venv/bin/python -m firebox run tinderbox.yml

# Optional: import a project's architecture makeup as the operator.
.venv/bin/python -m kindling.makeup path/to/primitives.yaml --project myproj --name MyProj --key .data/keys/oscar

# Start the Web UI in another shell: http://localhost:5188
cd ui && pnpm install && pnpm exec vite
```

| Name | Role | Signs in to |
|---|---|---|
| `olga` | `Work/lead` | read a project's makeup; add projects; say which task depends on which; assign a task that is ready, to the workshop; follow every message of each task, what the worker's agent did, and see a parked turn and why |
| `olga` | `Plan/lead` | ask the planner for a plan of a goal; accept or decline each proposal; follow what the planner did |
| `olga` | `Triage/lead` | submit tasks for classification and policy banding; decide escalated tasks (`proceed`, `deferred`, or `dropped`) |
| `rita` | `Work/reviewer` | take a sealed patch by its commit, or send it back with what to fix; follow every message of each task and what the agents did |
| `oscar` | `operator` | put a project's makeup into the knowledge base; release a parked turn; see how far the bridge has come |

Sign in with the name and the key in its file, and the role under "As". Olga is bound to `Work/lead`, `Plan/lead`, and `Triage/lead`, and can switch between them in one click via `PATCH /session` without signing out (friction 016). A browser keeps one cookie for `localhost`, so two people at once need two browsers, or a normal and a private window.

### A plan

As `Plan/lead`, on "Plans": a goal is one sentence. The function of the root file proposes a task for each component that the goal names by its id, `small:board` say, and finishes; the agent of `agent.yml` reads the project's components and decides. Each proposal shows its component by name, and one about a component that the project does not have says so before it is accepted. An accepted proposal is a task on the board, about its component; a declined one is nothing in the knowledge base.

**A proposal about a component that is not there, accepted.** The engine takes the `Accept`: that is the protocol's to say. The bridge cannot link the task to a component that is not there, so it sets the whole entry aside and makes no task (`docs/bridge.md`, "An entry that cannot be applied"). The operator sees it on the page under "Consumers of the log" as `bridge: n of n, 1 set aside`, and in `GET /consumers` as `{"offset": ..., "error": "NotFound", "why": ...}` with the component's id in `why`; the bridge's line in the deployment's output is `NOT APPLIED the entry at offset ...`. Once the component is put in with `kindling.makeup`, "Retry" makes the task. `tests/test_plan.py` holds the set-aside entry.

`kindling.makeup` reads a file of the form of `primitives.yaml`: `--root` is where its paths are taken from (`.` by default), `--api` the deployment (`http://localhost:8765`), `--as` the principal (`oscar`). Each id of the makeup begins with the project's id and a colon, and a second run writes only what differs: a component, document or section that the file no longer has is taken away.

To start again from nothing, stop the deployment and delete `.data/`.

### The operator's parts, and a change while it runs

As `operator`, the page shows each part of the deployment with its class and its state, a failed part with its error, and each change as it comes (`GET /parts`, `GET /parts/events`, for who holds `kindling.parts:read`). A part that fails is restarted by the `supervisor` entry after 1, 2 and 4 seconds, and at its fourth failure within a minute it is left failed while the rest runs on.

A function at a role that raises an error which the retry policy does not name fails its own part, `worker` or `planner`, and no other. The runtime runs on: the board answers, `GET /turns` answers, a page's stream of the log stays open, and what was assigned waits. Nothing is parked for it, and the turn is asked when the role has an actor again. Until Tinderbox changed on 2026-12-05 the part that failed was `runtime`, and seven parts went down with it (friction 019).

To change the deployment while it runs, edit the file, or a patch given by name, and send the process a hangup:

```bash
kill -HUP <the id of the process of python -m firebox run>
```

The run says `the deployment file was applied: replaced ...`. A part that was left failed is mounted again only when its own entry changed: after a broken worker, correct the worker's entry (friction 020 says what this was before). When the part `runtime` itself is replaced, a page's stream of the log stops; the page says so, and "Follow again" opens it (friction 022).

Run here: by hand on 2026-12-05, with a patch in a directory of the builder's that put `kindling.worker:broken` at the worker and moved what the deployment keeps; `kill -HUP` after the patch was corrected; and the same in `tests/test_parts.py`. Not run here: a hangup after an edit of `tinderbox.yml` itself.

### The agents at the worker and the planner

A separate step, and not what the tests run. `agent.yml` disables the two functions and adds an agent at each role with the knowledge tools; it names no model. What has to be given is this machine's own:

| What | Where |
|---|---|
| The endpoint, one that speaks OpenAI's chat completions | `url` of each of the two entries in `model.yml`, which git does not keep |
| The name of the model at it | `name` of each, in the same file |
| The key, when the endpoint takes one | the variable of the environment that `key_env` names, `KINDLING_MODEL_KEY` in the example; leave `key_env` out for none |

```bash
cp model.example.yml model.yml       # then fill in url and name
.venv/bin/python -m firebox plan tinderbox.yml --patch agent.yml --patch model.yml
.venv/bin/python -m firebox run tinderbox.yml --patch agent.yml --patch model.yml
```

Run here: `plan` with `model.example.yml` in place of `model.yml` (and so in the tests). Not run here: `run` with a model, which asks the endpoint for each turn of the worker and of the planner.

### The workspaces of the tasks, and the worker's files

The workshop of `tinderbox.yml` makes a workspace for each assigned task when the deployment gives the task's project a repository: a git repository on this machine, by the project's id, in a patch of this machine's own. `agent.yml` adds the `mcp` entry `shell`, which starts Kindling's MCP server, `python -m kindling.shell`, for the worker's agent.

```bash
cp repositories.example.yml repositories.yml     # then the path of each project's repository
.venv/bin/python -m firebox run tinderbox.yml --patch agent.yml --patch model.yml --patch repositories.yml
```

| When | The message | What happens in the project's repository |
|---|---|---|
| The deployment starts | | Each repository must be the top of a git repository with its branch, and not the checkout that Kindling runs from; otherwise the workshop's part fails. |
| Olga assigns a task, of its project | `Assign`, to the workshop | |
| The workshop makes the workspace | `Ready`, to the worker, with `workspace`: the branch `kindling/<task>` | A worktree under `.data/workspaces/trees/<task>`, on that new branch from the project's branch. |
| Or it cannot: no repository for the project, a task id that names no branch, git refuses | `Unavailable`, to the lead, with `reason`; `outcome` is `not_done` | Nothing. |
| The worker's agent is asked | | Before each ask, the workspace is put back to its last commit: what a failed ask wrote is gone. |
| The worker's agent works | | It lists, reads and writes the files of its own task's workspace, and runs commands in it in the ask's container; a path outside is refused. |
| The worker reports | `PatchN`, to the workshop | |
| The workshop commits it, and checks it | `SealedN`, to the reviewer, with `commitN` and `checkN` | A commit `PatchN of <task>` on `kindling/<task>`; with nothing changed, the branch's last commit. Then the project's check, in a worktree at that commit under `.data/workspaces/checks/<task>/`, in a container of its own; the worktree is taken away and the output kept by the commit's id. |
| Rita reads the patch | | The task's page, under "The patch": the difference from the commit that the workspace began from up to the last sealed commit (`GET /workspaces/{task}/patch?commit=`), whether the project's check passed, and what it printed (`GET /workspaces/{task}/check?commit=`). |
| Rita sends it back | `ReturnN`, to the worker | The worker goes on in the same workspace, from the sealed commit. |
| Rita takes it | `TakeN`, to the workshop, with `taken`: the commit's id, which the page copies | |
| The workshop merges it | `Merged`, to the lead, with `merge`; `outcome` is `done` | The commit is merged into the project's branch, with `--no-ff`, in the repository's own working tree; the worktree is taken away and the branch stays. |
| Or it cannot: a conflict, another branch checked out, a commit not of the task | `MergeFailed`, to the lead, with `reason`; `outcome` is `not_done` | A merge that git began is aborted: the project's branch has not moved. The worktree is taken away. |
| Rita sends back the third patch | `Drop`, to the workshop, then `Dropped`, to the lead; `outcome` is `not_done` | The worktree is taken away; nothing is merged. |

Each turn of the workshop is safe to ask twice: a second ask finds the worktree, the commit, the check's result or the merge that the first made. A failure of the domain is one of the messages above; anything else that the workshop raises is a bug, which fails its part, and the supervisor restarts it.

Run here: the tests, with the shell's script at the worker and a repository that each test makes; `plan` with `agent.yml` and `model.example.yml` (a test). Not run here: `run` by hand, with a model or without.

### The containers

Since iteration 8 every command of the worker's, and every project's check, runs in a Docker container, made by `kindling.sandbox`; `sandbox-exec` is gone. Each ask that runs commands has a container of its own: each ask of the worker, and each ask of the workshop that seals a patch of a project with a check.

| Moment | What happens |
|---|---|
| The deployment starts | The workshop removes each container with its deployment's label: what a killed deployment left. It touches no other container. |
| Before an ask of the worker | The workshop's listener of `Asking` puts the workspace back to its last commit, takes one of `containers` slots (`tinderbox.limits.Slots`), waiting while none is free, and starts the container `kindling-<id>-work-<task>`. Then the worker's actor is asked. An ask that waits is listed by `runtime.open()` with `begun: false`. |
| The worker calls `run` | Kindling's MCP server runs the command with `docker exec` in the container of the calling task, which it finds by its name: `<id>` is made from the directory of the workspaces. |
| The workshop seals a patch of a project with a check | The listener takes a slot; the workshop makes the check's worktree at the sealed commit, starts `kindling-<id>-check-<task>` on it, runs the check, and removes the container. |
| The ask ends, fails or is cancelled | The listener removes the container with every process in it, and gives the slot back. |
| Docker does not start a container | The ask fails with `ContainerNotStarted`, which Kindling's runtime plugin, `kindling.runtime:FactoryRuntime`, names as transient: the turn is asked again under `retry`, then parked, and the operator sees why (friction 034, 035). |

| Rule | Setting of the workshop's entry | In `tinderbox.yml` | `docker run` |
|---|---|---|---|
| How many containers exist at once | `containers` | 2 | (the listener's slots) |
| Memory, with no swap beyond it | `memory` | `1g` | `--memory 1g --memory-swap 1g` |
| Processes | `processes` | 256 | `--pids-limit 256` |
| Processors | `processors` | 2 | `--cpus 2` |
| The image, never pulled | `image`, and `image` of one project | none: `repositories.example.yml` names `python:3.13-slim` | `--pull never` and the image |
| The program | `docker` | `docker`, found on `PATH` | |
| Seconds for one command of the worker | `KINDLING_RUN_LIMIT` of the server | 30 | (at the limit, see below) |
| Seconds for a check | `limit` | 120 | (the same) |

| Rule that has no setting | `docker run` |
|---|---|
| The network: none | `--network none` |
| The image's files read-only; `/tmp` in memory, 128 MB, which counts toward the memory and is the command's home | `--read-only --tmpfs /tmp:rw,nosuid,nodev,size=128m,mode=1777` |
| The workspace, to read and write at its path on the host, because a git worktree records its absolute path; its `.git` file read-only | `--mount type=bind,src=W,dst=W` and `--mount type=bind,src=W/.git,dst=W/.git,readonly` |
| The project's repository, read-only at its path on the host; no other directory of the host | `--mount type=bind,src=R,dst=R,readonly` |
| Every capability dropped, no new privileges, the deployment's own user and not root | `--cap-drop ALL --security-opt no-new-privileges --user <uid>:<gid>` |
| A home, a temporary directory and the locale; nothing of the deployment's environment | `--env HOME=/tmp --env TMPDIR=/tmp --env LANG=C.UTF-8 --env LC_ALL=C.UTF-8`; the image's own variables stay |
| Kindling's label, and the name | `--label kindling.deployment=<id> --name kindling-<id>-<work or check>-<task>` |
| The first process, which waits, reaps, and on `SIGUSR1` ends every other process with the shell's own `kill` | `/bin/sh -c 'trap "kill -KILL -1" USR1; while :; do sleep 2147483647 & wait; done'` |
| Input: none | `docker exec` without `-i` |
| Output: the end of it, 16,000 bytes, with how many were cut | |

| What the tool says | When |
|---|---|
| `exit status N` and the output | The command ended. The status is the exit code of `docker exec` itself, which Docker reports. A command cannot write it (see "Found in review" in [docs/iteration-8.md](docs/iteration-8.md)). |
| `killed: a process went over the container's memory limit` | The container's count of processes killed for memory (`memory.events`) grew while the command ran. Kindling reads the count in a `docker exec` of its own before and after the command. The next command runs in the same container. |
| `ended: ... it was ended with every process in its container` | The time limit: `docker kill --signal USR1`, and the first process ends every other one. The container stays for the next command. |
| `the command could not start, because the container had no process left` | What earlier commands left running fills the limit of processes, so `docker exec` cannot start. Every process but the first is ended, and the command is started once more. |
| A refusal: `this turn has no container to run commands in` | The ask has no container: its project names no image. |

**A process that a command leaves running lives until the ask ends,** in its container, and uses the container's memory and processes. A command that leaves one holding its output returns about two seconds late: Docker waits that long for the output after the command has ended.

**Measured on this machine,** 2026-12-06, ten of each with `python:3.13-slim` (`tests/test_container.py`, `test_ten_containers_start_and_are_removed`, run with `-s`): a start takes 0.098 s at the median (0.086 to 0.130), the first command 0.033 s (0.030 to 0.037), a removal 0.050 s (0.045 to 0.055). A probe by hand before the tests gave the same: 0.100, 0.035 and 0.054 s.

**It fails closed.** With no `docker` program or no daemon, the server has no `run` tool, no container is made, and the workshop is not mounted when a project names a check. An image that is named and not on the machine fails the workshop's mount, and so does a project with a check and no image. No setting runs a command outside a container.

The settings of a real deployment: the workshop's entry in `tinderbox.yml`, and this machine's `docker` and `image` in `repositories.yml`; the server's `KINDLING_WORKSPACES`, `KINDLING_DOCKER` and `KINDLING_RUN_LIMIT` under `env` of the `mcp` entry `shell`. The first two must be the workshop's `directory` and `docker`, and nothing ties them (033).

### What the containers do not stop

- **The containers share one kernel,** the one of Docker Desktop's virtual machine. A container is a strong boundary against accident and against the obvious, and it is not a second machine.
- **The sum is not checked.** `containers` times `memory` must fit the virtual machine, which has 12.5 GB here and is shared with other services.
- **The workspace's disk is not bounded.** A command can fill the workspace until the host's disk is full.
- **What a command writes is read on the host,** by the server's file tools, the workshop's commit and the reviewer's patch. A link that leads out of the workspace is refused by the file tools and committed as a link.
- **Every branch of the project is readable.** The repository is mounted whole, so a worker can read the commits of another task of the same project.
- **What a command reads can leave through the model,** as before.
- **The deployment can start any container.** Whoever can change the deployment's settings can mount any path.
- **git in a container is not shown.** Neither image on this machine has git, so no test runs git in a container; the repository is mounted for it.
- **A workshop that is mounted again while the runtime runs** removes every container of its deployment, also those of asks that are at work: their next command is refused, and their next ask has a new container.

The tests, pyright, and the page's types:

```bash
.venv/bin/pip install -e ".[test]"
PYDANTIC_AI_NO_BANNER=1 .venv/bin/python -m pytest -q tests
cd ui && pnpm run build
```

The tests run each deployment on 8765, one at a time: stop a deployment of your own before them.

Each protocol document is made from its charter by Tinderbox's command, and checked in: `.venv/bin/python -m tinderbox.runtime compile protocols/work.charter`, and the same for `plan.charter`, `triage.charter`, and `integrate.charter`. A test holds each pair the same. The verdict of `Plan` shows it safe, and says that it does not complete: a plan finished with no proposal has no task's key (friction 017).

## What is built

| Part | Where | What |
|---|---|---|
| The ontology | `ontology.json` | `Project`, `Task`, `Component`, `Document`, `Section`; `of_project` and `depends_on` (task), `about` (task to component), `part_of` (component to project), `describes` (document to component), `section_of` (section to document); the enumerations `Outcome` and `DocumentKind` |
| The protocols | `protocols/work.charter`, `work.protocol.json` | `Work`, single-pass per enactment (`passId: String @key`, `<taskId>.p<attempt>`), with four roles: `lead` and `reviewer` (`User`), `worker` (`Agent`), and `workshop` (`Service`). `Assign` (with `taskId`, `projectId`, `attempt`, `priorCommit`, `priorFix`) to the workshop; `Ready` (with `workspace`) to the worker, or `Unavailable` (with `reason`) to the lead; `Patch` to the workshop; `Sealed` (with `commit` and `check`) to the reviewer; `Take` (with `taken`), `Return` (with `fix`), or `Drop` (with `dropReason`) to the workshop; then `Merged` (with `merge`), `MergeFailed` (with `reason`), `Returned`, or `Dropped` to the lead. Only the workshop binds `outcome` (`done`, `fixes`, `not_done`), and every ending does. Twelve messages; shown safe (`transfer`) and shown to complete (`one enactment`). |
| | `protocols/plan.charter`, `plan.protocol.json` | `Plan`, between the lead and the planner: `Ask` (the page mints `planId`); then rounds, each a `Propose` with a `taskId` that the planner mints, answered by `Accept` or `Decline`; `Finish` binds `summary`, which `Propose` adorns `nil`, so it ends the proposing. `acceptedBy` and `why` are `@private`, as the branch-only values of `Work` are. |
| The deployment | `tinderbox.yml` | Tinderbox's plugins: log, state, stock `runtime` with both protocols, a function at the worker and one at the planner, the knowledge server, the bridge, the trajectories of the agents' turns with their routes, the HTTP surface with `session` and `cors`; and Kindling's: the workshop at `Work/workshop` (`passes: 3`), the parts |
| The agents | `agent.yml`, `prompts/worker/`, `prompts/planner/`, `model.example.yml` | A patch given by name: the functions stand down, `agent` at `Work/worker` and at `Plan/planner`, each with Kindling's own `instructions` and `work` prompts, and `knowledge-tools` for both roles. The model is in `model.yml`, which git does not keep. |
| The grants | `setup.sh` | Olga is bound to `Work/lead` and `Plan/lead`, and each role is granted what she reads. The leads and the reviewer hold `runtime.log:read` and `trajectory.events:read`, and `Work/lead` `runtime.parked:read`; releasing and the consumers stay the operator's. The worker and the planner read `Project`, `Task`, `Component`, `Document`, `Section`, and nothing else. The bridge also reads `Project` and `Component`, to link a task to them. The workshop has no grant: it reads the project's id from `Assign`. |
| The parts | `src/kindling/parts.py`, `tinderbox.yml` | Kindling's own plugin, `kindling.parts:Parts`: it needs the app and the gate, reads the states of the plugins beside it through `ctx.home`, and hears `PluginChanged`, `PluginRemoved` and `PluginFailed`. `GET /parts`: each part with its id, its class, its state, what a pending part waits for and what a failed part failed with (the error's class and message), and the number of the next change; `GET /parts/events?from=`: each change from a number on, as server-sent events, kept in the process since the plugin was mounted. Both take `kindling.parts:read`, a noun that the plugin tells the gate is Kindling's own, and which `setup.sh` grants to the operator. |
| The supervisor | `tinderbox.yml` | `supervisor`, with `restarts: 3`, `within: 60`, `give_up: leave` |
| The workshop | `src/kindling/workshop.py`, `src/kindling/workspace.py`, `tinderbox.yml` | Kindling's actor of `Work/workshop`, `kindling.workshop:Workshop`, a subclass of `RoleActor`. Its actor, `Bench`, does the git work of a turn in a thread and fills the template: after `Assign` a git worktree of the project's repository on the branch `kindling/<task>`, under `.data/workspaces/trees/`, and `Ready`, or `Unavailable` with why; after `PatchN` a commit, the project's check on it in a container of its own, and `SealedN` with both; after a take the merge of the taken commit into the project's branch, the end of the worktree, and `Merged`, or `MergeFailed` with why; after `Drop` the end of the worktree and `Dropped`. Each turn asked twice does its work once. A project's repository is a setting, `repositories`, by the project's id. Before each ask of `Work/worker` it puts the task's workspace back to its last commit (`git reset --hard`, `git clean -fdx`), listening to `Asking`; then, for each ask that runs commands, it takes a slot of `containers`, starts the worker's container, and removes the container and gives the slot back at the ask's end ("The containers"). At its mount it removes what a killed deployment left. `GET /workspaces/{task}/patch?commit=`: the files and the difference from the commit that the workspace began from up to a commit of the task's branch, the branch's last with none, for a role of `Work` whose record has the task; any other role is 403 `NotOfTheTask`, and a commit that is not of the branch 404. `GET /workspaces/{task}/check?commit=`: the check of a sealed commit, its command, result, status and output, for the same roles; 404 when no check was run on it. A project's `check` and `image` are settings beside its repository; with a check named, the workshop is not mounted on a machine without Docker or without the image. Every git command names its repository and reads no configuration of the machine's; a repository that is the checkout Kindling runs from is refused at mount. |
| The containers | `src/kindling/sandbox.py` | `Containers`: the `docker` commands of one deployment's containers, by its label and their names; one method for each rule (`limits`, `network`, `filesystem`, `mounts`, `privileges`, `environment`); `available`, whether there is a program whose daemon answers, and `has`, whether an image is on the machine; `start`, which raises `ContainerNotStarted` (a `tinderbox.host.TransientError`); `run`, a command with `docker exec`, which ends every process of the container at the time limit, says when a process was killed for memory, and empties a container that has no process left; `remove`, only a container with the deployment's label; `remove_left`. `Rules`, the limits, refused when Docker would not take them. |
| The shell | `src/kindling/shell.py`, `agent.yml` | `kindling.shell:ShellMcp` (subclass of `tinderbox.mcp.McpTools`, needing `Toolsets` and `WorkshopInfo`) starts `python -m kindling.shell` for `Work/worker` with the prefix `shell` and injects `KINDLING_WORKSPACES`, `KINDLING_DOCKER`, and `KINDLING_RUN_LIMIT` (validating `run_limit < timeout`): `shell_list_files`, `shell_read_file`, `shell_write_file`, `shell_changes`, and `shell_run` (only when the machine has Docker). None names a task: the server parses `passId` from each call's `_meta`. A path that leaves the workspace or reaches into `.git` is refused, and the model is told so. |
| The review server & reviewer agent | `src/kindling/review.py`, `reviewer-agent.yml`, `prompts/reviewer/` | `kindling.review:ReviewMcp` (subclass of `tinderbox.mcp.McpTools[ReviewMcpConfig]`, needing `Toolsets` and `WorkshopInfo`) starts `python -m kindling.review` for `Work/reviewer` with prefix `review` and injects `KINDLING_WORKSPACES` via `env(ctx)`: `review_diff`, `review_list_files`, `review_read_file`, `review_grep`, `review_log`, and `review_check`, all read-only over git's object store at a validated commit SHA of the task's branch. Composable patch `reviewer-agent.yml` adds `review`, `reviewer-knowledge-tools`, and `reviewer-agent` over `tinderbox.yml` + `agent.yml` without affecting human-reviewer deployments. |
| The broken worker | `src/kindling/worker.py` | `kindling.worker:broken` raises `WorkerBroken` on every turn, which the retry policy does not name; what the test of the parts puts at the worker |
| The import | `src/kindling/makeup.py` | `python -m kindling.makeup`: a file of the form of `primitives.yaml` to a project's components, documents and a section for each heading of a document, written through the HTTP surface as one batch of what differs. The file is read as YAML as it is; a summary that is not a text is refused. |
| The worker as a function | `src/kindling/worker.py` | What the tests run at `Work/worker`: it answers each pass at once |
| The planner as a function | `src/kindling/planner.py` | What the tests run at `Plan/planner`: a task for each component that the goal names by its id, one a turn, with the `taskId` `<planId>.<n>`, and then `Finish` |
| The facts | `tinderbox.yml`, `bridge` | From `Plan`'s `Accept`: the task, with `title` and `brief`, linked `of_project` to its project and `about` to its component. From `Work`: what each message says of its task, `assigned_by`, `patchN`, `fixN`, `outcome` |
| Planning | `Plan`, and the page | A task is made from the lead's `Accept`; the page writes no task. Projects stay the operator's import (the lead can still add one by hand), and `depends_on` links stay the lead's own, on a task's page. |
| The page | `ui/` | The workshop's messages on a task's page, each in words: the workspace ready on its branch or unavailable and why, each sealed patch with its commit, the take with its commit, merged with the merge's commit or not merged and why, dropped; a task's state "with the workshop" between them. The lead's assignment carries the board's project; the reviewer's take names the sealed commit, copied from her turn. The patch of a task on its page, for the lead and the reviewer of `Work` (`kindling-patch`), up to the last sealed commit: the files, the difference with its added and removed lines, and "Read again". Sign in, to a role, and out; a project's board, each task with its component; a project's plans: ask for one, each proposal as it arrives with its component by name, accept or decline, whether the planner finished, and what it did; what the project is made of; a task's page with every message and parked turn of it, from the stream of the log alone, and what the worker's agent did; the operator's parked turns with why, and the consumers; the operator's parts with their states and each change as it comes (`kindling-parts`); a note when the runtime is not there, and when the stream of the log stopped, with "Follow again". An agent's turn is `kindling-trajectory`: its runs from `GET /trajectories`, then the stream of that turn from its last event. Elements with Lit's decorators: `kindling-app`, `kindling-plans`, `kindling-trajectory`, `kindling-parts`, `kindling-patch`. No timer. |
| Tests | `tests/` | A container, rule by rule, in containers that each test starts and removes, with mounts that it makes (`tests/test_container.py`): the workspace read and written, and a file that a command writes is the deployment user's on the host; the repository, the `.git` file and the image's files not written, `/tmp` written; another task's workspace, the data directory with its key, a directory beside them and the home not there; the network none, the test's own listener not reached; 80 MB in 64 MB killed and said, and the next command run; 24 processes in 16 refused, and the full container emptied for the next command; the processors; `/tmp` in memory with its size; the user and no capabilities; the environment and no input; a command at its limit ended with every process, the container staying; what a command leaves running living until the removal; the cap; no container, no command; one deployment's containers listed and removed and not another's; ten starts and removals measured; limits that Docker would not take refused; no mechanism, no command. The asks (`tests/test_asks.py`, with the tests' plugin `opened:Opened`, which gives `runtime.open()` a route): two workers at once, each in its container, neither seeing the other's workspace, one's command over 64 MB killed and the model told, its next command run; with `containers: 1` the second ask waiting with `begun: false`, never two containers and never two begun; a stop with one ask at work past the grace and one waiting, no container left, a start again, a kill that leaves one, and the next start that removes it; a name in use that Docker refuses, the turn asked again and parked with `ContainerNotStarted`, the other container untouched, and a release after which the task goes on. The tool and the check (`tests/test_commands.py`): the agent runs commands and sees their output, a command at its limit, each call in the trajectory; a sealed patch with `passed`, `failed`, `failed` at the limit and `none`, the output read by the reviewer and the lead and refused to others; the server's `run` in the container of the task, a refusal without one, and no `run` without the mechanism; the workshop refused with a check and no mechanism, an image that is not there, and a check with no image; a check's container gone with its ask. Each deployment of the tests has a git repository that the test makes, for the projects `small`, `P-1` and `p`. The workshop (`tests/test_workshop.py`, with `scripted.ShellWorker`): the worker asked once, after `Ready`, with `workspace` in its record; a file written through the server is in its task's workspace and nowhere else, a path outside is refused and the model sees it, a write while the model decides does not run, each call is in the trajectory; the reviewer's turn has the commit's id and the route the patch up to it, and the lead of `Plan` and the operator are refused; no consumer of Kindling's; a project with no repository and a task id that names no branch, each `Unavailable` with why and `not_done`; a patch sent back is worked on in the same workspace, each pass a commit in the reviewer's record and the route up to each, and the take `Merged` into `main` with the merge's commit; two tasks write a file of one name, each in its own workspace, the first take merged and the second `MergeFailed` on the conflict with `main` unmoved; an ask that wrote a file and failed, and the next ask that finds the workspace at its last commit; the workshop's actor asked twice for each of its turns on a host of the test's own, doing its work once. A path of `Work` that ends without `outcome` is refuted by the verifier. The parts, read by the operator and refused to the lead; a broken worker that fails the runtime, three restarts and the part given up, the board still read and the task waiting, then the corrected file and `SIGHUP`, the runtime active and the task done, in one process; The four questions of `Plan` on the host; both charters and their documents; a plan over HTTP with the function at the planner, one proposal accepted, assigned and taken, one declined; an accepted proposal about a component that is not there; the planner's agent reading the components, proposing two tasks and finishing, and the trajectories of a planner's and a worker's turn read by both leads and the reviewer; the story with the function at the worker; the lead's and the reviewer's streams; the import twice; the worker's agent; a parked turn; the plan of the agents' deployment; iteration 1's second tab, blocked task and page of another origin. The agents are `tests/scripted.py`, Pydantic AI's `FunctionModel` behind subclasses of `AgentRole`. |

## What Richard said

- On the name: "I think 'kindling' is a nicer name for it: it's what lets you create something that grows."
- On what it is for: the application he had built on the platform (`~/Projects/agents/knap`) "used a broad range of features so I was looking for friction for building a non-trivial application backed by the platform. I want to do that as a demo application in this repo. It's less contrived than the examples."
- On the knowledge base: "It also lets us use the ontology for modeling the projects being built - tinderbox itself has a YAML file describing the primitives and for large projects with lots of reference material the knowledge base could be useful."
- On where it goes: "At some point kindling can be building itself, which would be interesting recursion."
- On the page's elements (2026-12-04): "I've noticed that the Lit elements in the UI don't use decorators. Pass on that they should."
- On who builds it: "I'd like to hand that off to an Opus 5.5 sub-agent", and "It would be useful to have the agent report any friction and be able to either stop and make feature requests if it finds something awkward, or record it for a second iteration."

## Two purposes

1. **A demonstration** of a real application on Tinderbox.
2. **A test of Tinderbox by use.** Whoever builds Kindling stands for a programmer who has Tinderbox's documents and nothing else. What was awkward, missing or surprising is written down as a note in [docs/friction/](docs/friction/README.md), and decides what Tinderbox gets next.

## How it is separate from Tinderbox

- Kindling is a project of its own, with its own `pyproject.toml`, and depends on Tinderbox. Tinderbox does not know that Kindling exists: nothing under `src/tinderbox` imports it, and `tests/test_components.py` at the root refuses such an import.
- **There is no backend of Kindling's own between the page and Tinderbox.** A page in the browser talks to Tinderbox's HTTP surface with a session cookie. What Kindling adds to a deployment, it adds as plugins that the deployment file names as `module:Class`.
- The line between a plugin and what is outside:

| Question | If yes |
|---|---|
| Does it decide a turn of a role? | An actor plugin. A person or another system decides from outside, with a token. |
| Does a protocol depend on it: a role needs what it did before the role acts, a workspace or a commit? | A service role of the protocol, with an actor plugin that does the work in its turn and says what came of it, a failure too, in a message. A consumer of the log cannot be in time for it (iteration 6). |
| Does it keep something durable in step with the log, which no role waits for? | A consumer plugin, so an operator sees its place and can retry and rewind it. |
| Does it give an agent something to call? | A tools plugin. What is called may run outside, as a sandboxed shell does. |
| Does it read or watch the parts of the deployment? | A plugin in the same group, through `ctx.home` and the kernel's events, as `kindling.parts:Parts` does. It needs nothing of what it watches, so it stays when they go. |
| None of these | Outside: the page, and whoever takes part as a role. |

## Layout

```
kindling/
  pyproject.toml        depends on tinderbox-runtime[mcp]
  tinderbox.yml         the deployment, with the function at the worker
  agent.yml             the patch that lays the agent over the worker
  model.example.yml     the form of model.yml, this machine's model (not kept by git)
  ontology.json         the knowledge base's ontology
  setup.sh              makes the knowledge base, the grants and the principals under .data/
  protocols/            the charter and its protocol document
  prompts/worker/       the agent's prompts, Kindling's own
  repositories.example.yml  the form of repositories.yml, this machine's repositories of the projects (not kept by git)
  src/kindling/         the worker and the planner as functions; the import of a makeup; the plugin of the parts;
                        the workshop, the actor of Work/workshop, and the MCP server of the workspaces' files;
                        the containers of the asks that run commands; the runtime with its retry policy
  ui/                   the page
  tests/                the tests, a small project's makeup, and the model of the tests
  docs/
    iteration-1.md      what the first iteration is
    iteration-2.md      what the second iteration is
    iteration-3.md      what the third iteration is
    iteration-4.md      what the fourth iteration is
    iteration-5.md      what the fifth iteration is
    iteration-6.md      what the sixth iteration is
    iteration-7.md      what the seventh iteration is
    friction/           one note for each finding
  BRIEF.md              the standing rules for whoever builds it
```

## Direction, not yet planned

- A forge for pull requests; an agent at the reviewer. A setting that opens the network to a project's check.
- A taken patch that is loaded into the running factory (firebox's `hmr`).
- A decision model that classifies a task before anyone starts it.
- A planner that proposes which task depends on which, and a plan that is revised.
- Kindling as one of its own projects.
