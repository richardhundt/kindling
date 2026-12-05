# Kindling

A software factory built on [Tinderbox](../../README.md): tasks as a dependency graph, taken from assignment to an outcome by protocols, with agents, functions and people at the roles.

**Since iteration 4 was built, the same day:** Tinderbox's runtime takes an actor at any time, and an actor's fault is its own part's. So a broken worker now fails the part `worker` alone, the supervisor restarts that part alone, and the operator corrects the worker's entry and nothing else. Claude changed `tests/test_parts.py` and this file to say so; what the status below says of `runtime` is how it was when the builder ran it.

**Status, 2026-12-05, iteration 5:** built by Claude on iteration 4 ([docs/iteration-5.md](docs/iteration-5.md)): the worker's agent changes files in a workspace of its task. Kindling's MCP server, `kindling.shell`, lists, reads and writes the files of one task's workspace and shows what changed, and runs no command; Tinderbox's `mcp` plugin starts it and offers it to `Work/worker`, and the server finds the task in each call's `_meta`. A second plugin of Kindling's, `kindling.workspaces:Workspaces`, follows the log: a git worktree of the project's repository on the branch `kindling/<task>` at `Assign`, a commit at each patch, a merge into the project's branch at a take. The reviewer and the lead read the patch, the difference that git computes, over `GET /workspaces/{task}/patch` and on the task's page. Both are in `agent.yml`; the root file keeps the function at the worker. The five questions were answered first: each call carries its own task's keys (MCP-3); a plugin of the deployment's own can follow the log from its own place and be retried, but writes all of it itself (026); each MCP call is in the trajectory with its arguments and result; a turn asked again finds what the failed ask wrote (027); the tools are closed while the model decides (AGENT-6, and a test). The worker's ask waits for the workspaces, because the dispatcher does not (024). `tests/test_workspaces.py` runs it with a model of the tests and repositories that the tests make. Seen in a browser by the builder, as the reviewer, in a hand run with the shell's script at the worker and a repository under `.data/`: the task's page with the patch of two files and its added lines, the worker's run with each shell call, its arguments and result, and the closed write while it decided; "Take the patch", after which the repository's `main` had the merge commit `Take T-1` over `Patch1 of T-1`. After the take, the patch on the page did not say that the workspace had ended: the page reads it when it hears the take, and the plugin can end the workspace after that. "Read again" was not tried. That hand run did not end on an interrupt (028). Not seen in a browser: a patch sent back, the lead's page, the operator's consumers with `workspaces`. The builder asked no model, and no git command reached a repository that it did not make. What was awkward is in [docs/friction/](docs/friction/README.md), 023 to 028. Richard has not reviewed it.

**Before, iteration 4:** built by Claude on iteration 3 ([docs/iteration-4.md](docs/iteration-4.md)): Kindling's first plugin, `kindling.parts:Parts`, lists each part of the deployment with its class and its state, and a failed part's error, and streams each change, to the operator alone (`kindling.parts:read`); a `supervisor` entry restarts a failed part three times within a minute and then leaves it failed; the operator's page shows the parts and follows their changes. The five questions of the iteration were answered first, by the documents and by a hand run of the root file: a deployment's plugin guards its routes with a scope of its own; a broken function at a role fails the part `runtime`, not its own, and seven parts go down and come back with it (friction 019); the turn waits and is asked again, and is not parked; the routes of `Parts` stay, and the lead's reach the runtime that is mounted now; her session holds, and her page's stream of the log does not come back by itself (022). A correction of the worker's entry alone does not bring back the runtime that was given up: the operator changes the runtime's entry too (020). `tests/test_parts.py` runs steps 2 to 4 in one process. Seen in a browser by the builder, as the operator, with a hand run of the broken worker: the parts, the four failures and three restarts as they came, `runtime` failed with `WorkerBroken`, and after `SIGHUP` each part active again with no reload; the page's stream of the log stopped and came back on "Follow again". Not seen in a browser: the lead's page while the runtime is failed, two people at once. The builder asked no model. What was awkward is in [docs/friction/](docs/friction/README.md), 019 to 022. Richard has not reviewed it.

**Before, iteration 3:** built by Claude on iteration 2 ([docs/iteration-3.md](docs/iteration-3.md)): a second protocol, `Plan`, in which the lead asks for a plan of a goal and a planner proposes tasks one at a time, each a round with a `taskId` that the planner mints, until it finishes; a task exists because the lead accepted it, and the bridge makes it with its links to its project and its component; the planner is a function in the root file and an agent in `agent.yml`; the page has a plan's page and shows what an agent did in each turn, following an open run on the stream; the page's elements use Lit's decorators. The four questions of the iteration were answered first, on the host (`tests/test_plan_questions.py`): yes to each. The builder asked no model. Seen in a browser by the builder, with the scripted agents of the tests at both roles (no endpoint): the lead as `Plan/lead` asked for a plan, saw its two proposals and the finish, accepted one and declined the other, and read the planner's three runs; as `Work/lead` she opened the accepted task, assigned it, and the worker's run came to the open page from the stream; the reviewer read the same run. Not seen in a browser: a proposal about a component that is not there (the scripted agent proposes only what it read), a run that stays open for a while, the operator's page. Claude then checked the work (21 tests, pyright and the page's type check, nothing written outside `apps/kindling/`) and ran the deployment with both agents once by hand against a model. Over HTTP: a goal for Tinderbox; the planner read the knowledge base in ten tool calls and proposed one task after 165 seconds, with the id `TRAJ-14` of its own choosing, then finished in a second run; the accepted task was in the knowledge base with both links; the worker reported a patch of 4,876 characters after 240 seconds and the reviewer took it; nothing was parked and the bridge was level with the log. In a browser, as `Plan/lead`: a second goal, the planner's run followed on the open page as it grew, with no reload, and its first proposal arriving after about seven minutes while the planner went on to its next ask. Not seen in a browser by anyone: a proposal about a component that is not there, the operator's page, two people at once. A stop by interrupt with a stream open waited out the grace, as note 018 says. What was awkward is in [docs/friction/](docs/friction/README.md), 016 to 018. Richard has not reviewed it.

**Before, iteration 2:** ([docs/iteration-2.md](docs/iteration-2.md)) is built by Claude on iteration 1 ([docs/iteration-1.md](docs/iteration-1.md)): a project's makeup in the knowledge base, imported from a file; a task about a component; an agent at the worker, laid over the function by a named patch; the lead and the reviewer following every message of the log; a parked turn that the lead sees and the operator releases. The story runs as tests over HTTP, the agent with Pydantic AI's function model in place of an endpoint. The builder asked no model. Claude then ran the agent's deployment once by hand against a model, in a browser, one person after another: the lead read the makeup of Tinderbox (19 components, 16 documents, 197 sections), added a task about the kernel and assigned it; the agent read the knowledge base and reported a patch that names the document, its section and the rules it rests on; the reviewer sent it back as too long, the second patch did what she asked, and she took it; each message came to the page that was open with no reload; the operator's page showed no parked turn and the bridge level with the log. The two passes took 18 requests to the model, and the first ran to its limit of ten while it read. Not seen in a browser: two people signed in at once, a parked turn, a task that depends on another. Under the page's dev server the console has an error, `wa-icon` defined twice; the page works, and the built page did not show it for the builder. What was awkward is in [docs/friction/](docs/friction/README.md). Richard has not reviewed it.

## Run it

Each command was run as it is written here, from the root of the checkout.

```bash
_venv/bin/pip install -e apps/kindling --no-deps -q

# Once: the knowledge base, the roles and grants of both protocols, and three people.
# Each key is written to apps/kindling/.data/keys/<name>, and printed nowhere.
apps/kindling/setup.sh

# The deployment, with the function at the worker: the HTTP surface at
# http://localhost:8765 (its API at /docs).
_venv/bin/python -m firebox run apps/kindling/tinderbox.yml

# In another shell, while it runs: Tinderbox's makeup, as the operator.
# Run again, it says "nothing changed".
_venv/bin/python -m kindling.makeup docs/contributing/architecture/primitives.yaml --project tinderbox --name Tinderbox --key apps/kindling/.data/keys/oscar

# The page, in another shell: http://localhost:5188
cd apps/kindling/ui && pnpm install && pnpm exec vite
```

| Name | Role | Signs in to |
|---|---|---|
| `olga` | `Work/lead` | read a project's makeup; add projects; say which task depends on which; assign a task that is ready; follow every message of each task, what the worker's agent did, and see a parked turn and why |
| `olga` | `Plan/lead` | ask the planner for a plan of a goal; accept or decline each proposal; follow what the planner did |
| `rita` | `Work/reviewer` | take a patch, or send it back with what to fix; follow every message of each task and what the agents did |
| `oscar` | `operator` | put a project's makeup into the knowledge base; release a parked turn; see how far the bridge has come |

Sign in with the name and the key in its file, and the role under "As". Olga has two roles and a session is for one (friction 016): she signs in as `Plan/lead` to plan and as `Work/lead` to assign, and signs out to change. A browser keeps one cookie for `localhost`, so two people at once need two browsers, or a normal and a private window.

### A plan

As `Plan/lead`, on "Plans": a goal is one sentence. The function of the root file proposes a task for each component that the goal names by its id, `small:board` say, and finishes; the agent of `agent.yml` reads the project's components and decides. Each proposal shows its component by name, and one about a component that the project does not have says so before it is accepted. An accepted proposal is a task on the board, about its component; a declined one is nothing in the knowledge base.

**A proposal about a component that is not there, accepted.** The engine takes the `Accept`: that is the protocol's to say. The bridge cannot link the task to a component that is not there, so it sets the whole entry aside and makes no task (`docs/bridge.md`, "An entry that cannot be applied"). The operator sees it on the page under "Consumers of the log" as `bridge: n of n, 1 set aside`, and in `GET /consumers` as `{"offset": ..., "error": "NotFound", "why": ...}` with the component's id in `why`; the bridge's line in the deployment's output is `NOT APPLIED the entry at offset ...`. Once the component is put in with `kindling.makeup`, "Retry" makes the task. `tests/test_plan.py` holds the set-aside entry.

`kindling.makeup` reads a file of the form of `primitives.yaml`: `--root` is where its paths are taken from (`.` by default), `--api` the deployment (`http://localhost:8765`), `--as` the principal (`oscar`). Each id of the makeup begins with the project's id and a colon, and a second run writes only what differs: a component, document or section that the file no longer has is taken away.

To start again from nothing, stop the deployment and delete `apps/kindling/.data/`.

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
| The endpoint, one that speaks OpenAI's chat completions | `url` of each of the two entries in `apps/kindling/model.yml`, which git does not keep |
| The name of the model at it | `name` of each, in the same file |
| The key, when the endpoint takes one | the variable of the environment that `key_env` names, `KINDLING_MODEL_KEY` in the example; leave `key_env` out for none |

```bash
cp apps/kindling/model.example.yml apps/kindling/model.yml       # then fill in url and name
_venv/bin/python -m firebox plan apps/kindling/tinderbox.yml --patch apps/kindling/agent.yml --patch apps/kindling/model.yml
_venv/bin/python -m firebox run apps/kindling/tinderbox.yml --patch apps/kindling/agent.yml --patch apps/kindling/model.yml
```

Run here: `plan` with `model.example.yml` in place of `model.yml` (and so in the tests). Not run here: `run` with a model, which asks the endpoint for each turn of the worker and of the planner.

### The workspaces of the tasks, and the worker's files

`agent.yml` also has the plugin `workspaces` and the `mcp` entry `shell`, which starts Kindling's MCP server, `python -m kindling.shell`, for the worker's agent. A project gets a workspace for each assigned task when the deployment gives the project a repository: a git repository on this machine, by the project's id, in a third patch of this machine's own.

```bash
cp apps/kindling/repositories.example.yml apps/kindling/repositories.yml     # then the path of each project's repository
_venv/bin/python -m firebox run apps/kindling/tinderbox.yml --patch apps/kindling/agent.yml --patch apps/kindling/model.yml --patch apps/kindling/repositories.yml
```

| When | What happens in the project's repository |
|---|---|
| The deployment starts | Each repository must be the top of a git repository with its branch, and not the checkout that Kindling runs from; otherwise the plugin fails. |
| Olga assigns a task | A worktree under `.data/workspaces/trees/<task>`, on a new branch `kindling/<task>` from the project's branch. |
| The worker's agent works | It lists, reads and writes the files of its own task's workspace; a path outside is refused, and nothing runs a command. |
| The worker reports `PatchN` | What it changed is committed on `kindling/<task>`, as `PatchN of <task>`. |
| Rita reads the patch | The task's page, under "The patch": the difference from the commit that the workspace began from to the branch's last commit (`GET /workspaces/{task}/patch`). |
| Rita sends it back | The worker goes on in the same workspace, with what it wrote before. |
| Rita takes it | The branch is merged into the project's branch, with `--no-ff`, in the repository's own working tree, which must have that branch checked out; the worktree is taken away and the branch stays. |
| Rita drops it | The worktree is taken away; nothing is merged. |

Run here: `plan` with `agent.yml` and `model.example.yml` (a test), and `run` with `agent.yml` and a patch of the builder's in place of `model.yml` and `repositories.yml`, which put the tests' scripted worker (`PYTHONPATH=apps/kindling/tests`, `scripted:ShellWorker`) at the worker and a repository under `.data/` at the project `small`. Not run here: `run` with a model.

The operator sees `workspaces` under "Consumers of the log" beside the bridge. An entry that it could not apply, a take whose project's repository has another branch checked out, say, is set aside with why, and "Retry" tries it again. A project with no repository gets no workspace, and the worker's shell tools then refuse with that.

The tests, pyright, and the page's types:

```bash
PYDANTIC_AI_NO_BANNER=1 _venv/bin/python -m pytest -q -p no:cacheprovider apps/kindling/tests
~/Projects/flint-platform/_venv/bin/pyright --pythonpath _venv/bin/python apps/kindling/src apps/kindling/tests
cd apps/kindling/ui && pnpm run build
```

The tests run each deployment on 8765, one at a time: stop a deployment of your own before them.

Each protocol document is made from its charter by Tinderbox's command, and checked in: `_venv/bin/python -m tinderbox.runtime compile apps/kindling/protocols/work.charter`, and the same for `plan.charter`. A test holds each pair the same. The verdict of `Plan` shows it safe, and says that it does not complete: a plan finished with no proposal has no task's key (friction 017).

## What is built

| Part | Where | What |
|---|---|---|
| The ontology | `ontology.json` | `Project`, `Task`, `Component`, `Document`, `Section`; `of_project` and `depends_on` (task), `about` (task to component), `part_of` (component to project), `describes` (document to component), `section_of` (section to document); the enumerations `Outcome` and `DocumentKind` |
| The protocols | `protocols/work.charter`, `work.protocol.json` | `Work`: `Assign`, then up to three passes of `PatchN` and `TakeN` or `ReturnN`; after the third, `Take3` or `Drop`. Each ending binds `outcome` and goes to the lead. Unchanged since iteration 1. |
| | `protocols/plan.charter`, `plan.protocol.json` | `Plan`, between the lead and the planner: `Ask` (the page mints `planId`); then rounds, each a `Propose` with a `taskId` that the planner mints, answered by `Accept` or `Decline`; `Finish` binds `summary`, which `Propose` adorns `nil`, so it ends the proposing. `acceptedBy` and `why` are `@private`, as the branch-only values of `Work` are. |
| The deployment | `tinderbox.yml` | Tinderbox's plugins only: log, state, runtime with both protocols, a function at the worker and one at the planner, the knowledge server, the bridge, the trajectories of the agents' turns with their routes, the HTTP surface with `session` and `cors` |
| The agents | `agent.yml`, `prompts/worker/`, `prompts/planner/`, `model.example.yml` | A patch given by name: the functions stand down, `agent` at `Work/worker` and at `Plan/planner`, each with Kindling's own `instructions` and `work` prompts, and `knowledge-tools` for both roles. The model is in `model.yml`, which git does not keep. |
| The grants | `setup.sh` | Olga is bound to `Work/lead` and `Plan/lead`, and each role is granted what she reads. The leads and the reviewer hold `runtime.log:read` and `trajectory.events:read`, and `Work/lead` `runtime.parked:read`; releasing and the consumers stay the operator's. The worker and the planner read `Project`, `Task`, `Component`, `Document`, `Section`, and nothing else. The bridge also reads `Project` and `Component`, to link a task to them. |
| The parts | `src/kindling/parts.py`, `tinderbox.yml` | Kindling's own plugin, `kindling.parts:Parts`: it needs the app and the gate, reads the states of the plugins beside it through `ctx.home`, and hears `PluginChanged`, `PluginRemoved` and `PluginFailed`. `GET /parts`: each part with its id, its class, its state, what a pending part waits for and what a failed part failed with (the error's class and message), and the number of the next change; `GET /parts/events?from=`: each change from a number on, as server-sent events, kept in the process since the plugin was mounted. Both take `kindling.parts:read`, a noun that the plugin tells the gate is Kindling's own, and which `setup.sh` grants to the operator. |
| The supervisor | `tinderbox.yml` | `supervisor`, with `restarts: 3`, `within: 60`, `give_up: leave` |
| The workspaces | `src/kindling/workspaces.py`, `src/kindling/workspace.py`, `agent.yml` | Kindling's second plugin, `kindling.workspaces:Workspaces`, a consumer of the log beside the bridge: at `Assign` it makes the task's workspace, a git worktree of its project's repository on the branch `kindling/<task>`, under `.data/workspaces/trees/`; at each `PatchN` it commits what the worker changed; at a `TakeN` it merges the task's branch into the project's branch and ends the workspace; at `Drop` it ends it and keeps the branch. The project of a task is its `of_project` link, read as the role `workspaces`; a project's repository is a setting, `repositories`, by the project's id, and a project with none gets no workspace. Its place is `place.json` beside the workspaces; what it cannot apply is set aside, tried again at its start and on the operator's "Retry". An ask of the worker waits until it has applied what the log had (friction 024). `GET /workspaces/{task}/patch`: the files and the difference from the commit that the workspace began from to the branch's last commit, for a role of `Work` whose record has the task; any other role is 403 `NotOfTheTask`. Every git command names its repository and reads no configuration of the machine's; a repository that is the checkout Kindling runs from is refused at mount. |
| The shell | `src/kindling/shell.py`, `agent.yml` | `python -m kindling.shell`, an MCP server written with `fastmcp`, which the `mcp` entry `shell` starts and offers to `Work/worker` with the prefix `shell`: `shell_list_files`, `shell_read_file`, `shell_write_file`, `shell_changes`. No tool runs a command, and none names a task: the server reads the task from each call's `_meta`. A path that leaves the workspace or reaches into `.git` is refused, and the model is told so. The directory of the workspaces is given under `env`, since the server inherits nothing of the deployment's environment. |
| The broken worker | `src/kindling/worker.py` | `kindling.worker:broken` raises `WorkerBroken` on every turn, which the retry policy does not name; what the test of the parts puts at the worker |
| The import | `src/kindling/makeup.py` | `python -m kindling.makeup`: a file of the form of `primitives.yaml` to a project's components, documents and a section for each heading of a document, written through the HTTP surface as one batch of what differs. The file is read as YAML as it is; a summary that is not a text is refused. |
| The worker as a function | `src/kindling/worker.py` | What the tests run at `Work/worker`: it answers each pass at once |
| The planner as a function | `src/kindling/planner.py` | What the tests run at `Plan/planner`: a task for each component that the goal names by its id, one a turn, with the `taskId` `<planId>.<n>`, and then `Finish` |
| The facts | `tinderbox.yml`, `bridge` | From `Plan`'s `Accept`: the task, with `title` and `brief`, linked `of_project` to its project and `about` to its component. From `Work`: what each message says of its task, `assigned_by`, `patchN`, `fixN`, `outcome` |
| Planning | `Plan`, and the page | A task is made from the lead's `Accept`; the page writes no task. Projects stay the operator's import (the lead can still add one by hand), and `depends_on` links stay the lead's own, on a task's page. |
| The page | `ui/` | The patch of a task on its page, for the lead and the reviewer of `Work` (`kindling-patch`): the files, the difference with its added and removed lines, and "Read again". Sign in, to a role, and out; a project's board, each task with its component; a project's plans: ask for one, each proposal as it arrives with its component by name, accept or decline, whether the planner finished, and what it did; what the project is made of; a task's page with every message and parked turn of it, from the stream of the log alone, and what the worker's agent did; the operator's parked turns with why, and the consumers; the operator's parts with their states and each change as it comes (`kindling-parts`); a note when the runtime is not there, and when the stream of the log stopped, with "Follow again". An agent's turn is `kindling-trajectory`: its runs from `GET /trajectories`, then the stream of that turn from its last event. Elements with Lit's decorators: `kindling-app`, `kindling-plans`, `kindling-trajectory`, `kindling-parts`, `kindling-patch`. No timer. |
| Tests | `tests/` | The workspaces (`tests/test_workspaces.py`, with `scripted.ShellWorker` and a git repository that the test makes): a file written through the server is in its task's workspace and nowhere else, a path outside is refused and the model sees it, a write while the model decides does not run, each call is in the trajectory, the reviewer and the lead read the patch and the lead of `Plan` and the operator are refused; two tasks write a file of one name, each in its own workspace; a patch sent back is worked on in the same workspace, each pass a commit, and the take merges it into `main`. The parts, read by the operator and refused to the lead; a broken worker that fails the runtime, three restarts and the part given up, the board still read and the task waiting, then the corrected file and `SIGHUP`, the runtime active and the task done, in one process; The four questions of `Plan` on the host; both charters and their documents; a plan over HTTP with the function at the planner, one proposal accepted, assigned and taken, one declined; an accepted proposal about a component that is not there; the planner's agent reading the components, proposing two tasks and finishing, and the trajectories of a planner's and a worker's turn read by both leads and the reviewer; the story with the function at the worker; the lead's and the reviewer's streams; the import twice; the worker's agent; a parked turn; the plan of the agents' deployment; iteration 1's second tab, blocked task and page of another origin. The agents are `tests/scripted.py`, Pydantic AI's `FunctionModel` behind subclasses of `AgentRole`. |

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

- Kindling is a project of its own, with its own `pyproject.toml`, and depends on Tinderbox. Tinderbox does not know that Kindling exists: nothing under `src/tinderbox` imports it, and `tests/test_pieces.py` at the root refuses such an import.
- **There is no backend of Kindling's own between the page and Tinderbox.** A page in the browser talks to Tinderbox's HTTP surface with a session cookie. What Kindling adds to a deployment, it adds as plugins that the deployment file names as `module:Class`.
- The line between a plugin and what is outside:

| Question | If yes |
|---|---|
| Does it decide a turn of a role? | An actor plugin. A person or another system decides from outside, with a token. |
| Does it keep something durable in step with the log? | A consumer plugin, so an operator sees its place and can retry and rewind it. |
| Does it give an agent something to call? | A tools plugin. What is called may run outside, as a sandboxed shell does. |
| Does it read or watch the parts of the deployment? | A plugin in the same group, through `ctx.home` and the kernel's events, as `kindling.parts:Parts` does. It needs nothing of what it watches, so it stays when they go. |
| None of these | Outside: the page, and whoever takes part as a role. |

## Layout

```
apps/kindling/
  pyproject.toml        depends on tinderbox
  tinderbox.yml         the deployment, with the function at the worker
  agent.yml             the patch that lays the agent over the worker
  model.example.yml     the form of model.yml, this machine's model (not kept by git)
  ontology.json         the knowledge base's ontology
  setup.sh              makes the knowledge base, the grants and the principals under .data/
  protocols/            the charter and its protocol document
  prompts/worker/       the agent's prompts, Kindling's own
  repositories.example.yml  the form of repositories.yml, this machine's repositories of the projects (not kept by git)
  src/kindling/         the worker and the planner as functions; the import of a makeup; the plugin of the parts;
                        the plugin of the workspaces, and the MCP server of their files
  ui/                   the page
  tests/                the tests, a small project's makeup, and the model of the tests
  docs/
    iteration-1.md      what the first iteration is
    iteration-2.md      what the second iteration is
    iteration-3.md      what the third iteration is
    iteration-4.md      what the fourth iteration is
    iteration-5.md      what the fifth iteration is
    friction/           one note for each finding
  BRIEF.md              the standing rules for whoever builds it
```

## Direction, not yet planned

- A tool that runs a command, in a sandbox, so that the worker can build and test what it changed; a forge for pull requests; an agent at the reviewer.
- A taken patch that is loaded into the running factory (firebox's `hmr`).
- A decision model that classifies a task before anyone starts it.
- A planner that proposes which task depends on which, and a plan that is revised.
- Kindling as one of its own projects.
