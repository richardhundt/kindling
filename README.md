# Kindling

A software factory built on [Tinderbox](../../README.md): tasks as a dependency graph, taken from assignment to an outcome by protocols, with agents, functions and people at the roles.

**Status, 2026-12-04, iteration 3:** built by Claude on iteration 2 ([docs/iteration-3.md](docs/iteration-3.md)): a second protocol, `Plan`, in which the lead asks for a plan of a goal and a planner proposes tasks one at a time, each a round with a `taskId` that the planner mints, until it finishes; a task exists because the lead accepted it, and the bridge makes it with its links to its project and its component; the planner is a function in the root file and an agent in `agent.yml`; the page has a plan's page and shows what an agent did in each turn, following an open run on the stream; the page's elements use Lit's decorators. The four questions of the iteration were answered first, on the host (`tests/test_plan_questions.py`): yes to each. The builder asked no model. Seen in a browser by the builder, with the scripted agents of the tests at both roles (no endpoint): the lead as `Plan/lead` asked for a plan, saw its two proposals and the finish, accepted one and declined the other, and read the planner's three runs; as `Work/lead` she opened the accepted task, assigned it, and the worker's run came to the open page from the stream; the reviewer read the same run. Not seen in a browser: a proposal about a component that is not there (the scripted agent proposes only what it read), a run that stays open for a while, the operator's page. Claude then checked the work (21 tests, pyright and the page's type check, nothing written outside `apps/kindling/`) and ran the deployment with both agents once by hand against a model. Over HTTP: a goal for Tinderbox; the planner read the knowledge base in ten tool calls and proposed one task after 165 seconds, with the id `TRAJ-14` of its own choosing, then finished in a second run; the accepted task was in the knowledge base with both links; the worker reported a patch of 4,876 characters after 240 seconds and the reviewer took it; nothing was parked and the bridge was level with the log. In a browser, as `Plan/lead`: a second goal, the planner's run followed on the open page as it grew, with no reload, and its first proposal arriving after about seven minutes while the planner went on to its next ask. Not seen in a browser by anyone: a proposal about a component that is not there, the operator's page, two people at once. A stop by interrupt with a stream open waited out the grace, as note 018 says. What was awkward is in [docs/friction/](docs/friction/README.md), 016 to 018. Richard has not reviewed it.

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
| The import | `src/kindling/makeup.py` | `python -m kindling.makeup`: a file of the form of `primitives.yaml` to a project's components, documents and a section for each heading of a document, written through the HTTP surface as one batch of what differs. The file is read as YAML as it is; a summary that is not a text is refused. |
| The worker as a function | `src/kindling/worker.py` | What the tests run at `Work/worker`: it answers each pass at once |
| The planner as a function | `src/kindling/planner.py` | What the tests run at `Plan/planner`: a task for each component that the goal names by its id, one a turn, with the `taskId` `<planId>.<n>`, and then `Finish` |
| The facts | `tinderbox.yml`, `bridge` | From `Plan`'s `Accept`: the task, with `title` and `brief`, linked `of_project` to its project and `about` to its component. From `Work`: what each message says of its task, `assigned_by`, `patchN`, `fixN`, `outcome` |
| Planning | `Plan`, and the page | A task is made from the lead's `Accept`; the page writes no task. Projects stay the operator's import (the lead can still add one by hand), and `depends_on` links stay the lead's own, on a task's page. |
| The page | `ui/` | Sign in, to a role, and out; a project's board, each task with its component; a project's plans: ask for one, each proposal as it arrives with its component by name, accept or decline, whether the planner finished, and what it did; what the project is made of; a task's page with every message and parked turn of it, from the stream of the log alone, and what the worker's agent did; the operator's parked turns with why, and the consumers. An agent's turn is `kindling-trajectory`: its runs from `GET /trajectories`, then the stream of that turn from its last event. Elements with Lit's decorators: `kindling-app`, `kindling-plans`, `kindling-trajectory`. No timer. |
| Tests | `tests/` | The four questions of `Plan` on the host; both charters and their documents; a plan over HTTP with the function at the planner, one proposal accepted, assigned and taken, one declined; an accepted proposal about a component that is not there; the planner's agent reading the components, proposing two tasks and finishing, and the trajectories of a planner's and a worker's turn read by both leads and the reviewer; the story with the function at the worker; the lead's and the reviewer's streams; the import twice; the worker's agent; a parked turn; the plan of the agents' deployment; iteration 1's second tab, blocked task and page of another origin. The agents are `tests/scripted.py`, Pydantic AI's `FunctionModel` behind subclasses of `AgentRole`. |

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
| Does it decide a turn of a role? | A filler plugin. A person or another system decides from outside, with a token. |
| Does it keep something durable in step with the log? | A consumer plugin, so an operator sees its place and can retry and rewind it. |
| Does it give an agent something to call? | A tools plugin. What is called may run outside, as a sandboxed shell does. |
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
  src/kindling/         the worker and the planner as functions; the import of a makeup
  ui/                   the page
  tests/                the tests, a small project's makeup, and the model of the tests
  docs/
    iteration-1.md      what the first iteration is
    iteration-2.md      what the second iteration is
    iteration-3.md      what the third iteration is
    friction/           one note for each finding
  BRIEF.md              the standing rules for whoever builds it
```

## Direction, not yet planned

- A shell in a sandbox and a forge for pull requests at the worker, and an agent at the reviewer. Tinderbox has no plugin for an MCP server's tools yet.
- A decision model that classifies a task before anyone starts it.
- A planner that proposes which task depends on which, and a plan that is revised.
- Kindling as one of its own projects.
