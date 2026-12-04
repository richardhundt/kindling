# Kindling

A software factory built on [Tinderbox](../../README.md): tasks as a dependency graph, taken from assignment to an outcome by protocols, with agents, functions and people at the roles.

**Status, 2026-12-04:** iteration 2 ([docs/iteration-2.md](docs/iteration-2.md)) is built by Claude on iteration 1 ([docs/iteration-1.md](docs/iteration-1.md)): a project's makeup in the knowledge base, imported from a file; a task about a component; an agent at the worker, laid over the function by a named patch; the lead and the reviewer following every message of the log; a parked turn that the lead sees and the operator releases. The story runs as tests over HTTP, the agent with Pydantic AI's function model in place of an endpoint. The builder asked no model. Claude then ran the agent's deployment once by hand against a model, in a browser, one person after another: the lead read the makeup of Tinderbox (19 components, 16 documents, 197 sections), added a task about the kernel and assigned it; the agent read the knowledge base and reported a patch that names the document, its section and the rules it rests on; the reviewer sent it back as too long, the second patch did what she asked, and she took it; each message came to the page that was open with no reload; the operator's page showed no parked turn and the bridge level with the log. The two passes took 18 requests to the model, and the first ran to its limit of ten while it read. Not seen in a browser: two people signed in at once, a parked turn, a task that depends on another. Under the page's dev server the console has an error, `wa-icon` defined twice; the page works, and the built page did not show it for the builder. What was awkward is in [docs/friction/](docs/friction/README.md). Richard has not reviewed it.

## Run it

Each command was run as it is written here, from the root of the checkout.

```bash
_venv/bin/pip install -e apps/kindling --no-deps -q

# Once: the knowledge base, the protocol's roles and grants, and three people.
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
| `olga` | `Work/lead` | read a project's makeup; add projects and tasks, each about a component; assign a task that is ready; follow every message of each task, and see a parked turn and why |
| `rita` | `Work/reviewer` | take a patch, or send it back with what to fix; follow every message of each task |
| `oscar` | `operator` | put a project's makeup into the knowledge base; release a parked turn; see how far the bridge has come |

Sign in with the name and the key in its file. A browser keeps one cookie for `localhost`, so two people at once need two browsers, or a normal and a private window.

`kindling.makeup` reads a file of the form of `primitives.yaml`: `--root` is where its paths are taken from (`.` by default), `--api` the deployment (`http://localhost:8765`), `--as` the principal (`oscar`). Each id of the makeup begins with the project's id and a colon, and a second run writes only what differs: a component, document or section that the file no longer has is taken away.

To start again from nothing, stop the deployment and delete `apps/kindling/.data/`.

### The agent at the worker

A separate step, and not what the tests run. `agent.yml` disables the function and adds the agent with the knowledge tools; it names no model. What has to be given is this machine's own:

| What | Where |
|---|---|
| The endpoint, one that speaks OpenAI's chat completions | `url` in `apps/kindling/model.yml`, which git does not keep |
| The name of the model at it | `name` in the same file |
| The key, when the endpoint takes one | the variable of the environment that `key_env` names, `KINDLING_MODEL_KEY` in the example; leave `key_env` out for none |

```bash
cp apps/kindling/model.example.yml apps/kindling/model.yml       # then fill in url and name
_venv/bin/python -m firebox plan apps/kindling/tinderbox.yml --patch apps/kindling/agent.yml --patch apps/kindling/model.yml
_venv/bin/python -m firebox run apps/kindling/tinderbox.yml --patch apps/kindling/agent.yml --patch apps/kindling/model.yml
```

Run here: `plan` with `model.example.yml` in place of `model.yml` (and so in the tests). Not run here: `run` with a model, which asks the endpoint for each turn of the worker.

The tests, pyright, and the page's types:

```bash
PYDANTIC_AI_NO_BANNER=1 _venv/bin/python -m pytest -q -p no:cacheprovider apps/kindling/tests
~/Projects/flint-platform/_venv/bin/pyright --pythonpath _venv/bin/python apps/kindling/src apps/kindling/tests
cd apps/kindling/ui && pnpm run build
```

The tests run each deployment on 8765, one at a time: stop a deployment of your own before them.

The protocol document is made from its charter by Tinderbox's command, and checked in: `_venv/bin/python -m tinderbox.runtime compile apps/kindling/protocols/work.charter`. A test holds the two the same.

## What is built

| Part | Where | What |
|---|---|---|
| The ontology | `ontology.json` | `Project`, `Task`, `Component`, `Document`, `Section`; `of_project` and `depends_on` (task), `about` (task to component), `part_of` (component to project), `describes` (document to component), `section_of` (section to document); the enumerations `Outcome` and `DocumentKind` |
| The protocol | `protocols/work.charter`, `work.protocol.json` | `Work`: `Assign`, then up to three passes of `PatchN` and `TakeN` or `ReturnN`; after the third, `Take3` or `Drop`. Each ending binds `outcome` and goes to the lead. Unchanged since iteration 1. |
| The deployment | `tinderbox.yml` | Tinderbox's plugins only: log, state, runtime, the function at the worker, the knowledge server, the bridge, the trajectories of the agent's turns with their routes, the HTTP surface with `session` and `cors` |
| The agent | `agent.yml`, `prompts/worker/`, `model.example.yml` | A patch given by name: the function stands down, `agent` at `Work/worker` with Kindling's own `instructions` and `work` prompts, and `knowledge-tools` for that role. The model is in `model.yml`, which git does not keep. |
| The grants | `setup.sh` | The lead and the reviewer hold `runtime.log:read` and `trajectory.events:read`, and the lead `runtime.parked:read`; releasing and the consumers stay the operator's. The worker reads `Project`, `Task`, `Component`, `Document`, `Section`, and nothing else. |
| The import | `src/kindling/makeup.py` | `python -m kindling.makeup`: a file of the form of `primitives.yaml` to a project's components, documents and a section for each heading of a document, written through the HTTP surface as one batch of what differs. The file is read as YAML as it is; a summary that is not a text is refused. |
| The worker as a function | `src/kindling/worker.py` | What the tests run at `Work/worker`: it answers each pass at once |
| The facts | `tinderbox.yml`, `bridge` | What each message says of its task: `assigned_by`, `patchN`, `fixN`, `outcome` |
| Planning | the page | The lead writes projects, tasks, `depends_on` and `about` links to the knowledge base directly; they are not messages of a protocol. |
| The page | `ui/` | Sign in and out; a project's board, each task with its component; what the project is made of, each document opened to its sections; a task's page with every message and parked turn of it, from the stream of the log alone; the operator's parked turns with why, and the consumers. No timer. |
| Tests | `tests/` | The story with the function at the worker; the lead's and the reviewer's streams; the import twice; the agent reading the component and reporting a patch; a parked turn that the lead sees and may not release and the operator releases; the plan of the agent's deployment; and iteration 1's second tab, blocked task and page of another origin. The agent is `tests/scripted.py`, Pydantic AI's `FunctionModel` behind a subclass of `AgentRole`. |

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
  src/kindling/         the worker as a function; the import of a makeup
  ui/                   the page
  tests/                the tests, a small project's makeup, and the model of the tests
  docs/
    iteration-1.md      what the first iteration is
    iteration-2.md      what the second iteration is
    friction/           one note for each finding
  BRIEF.md              the standing rules for whoever builds it
```

## Direction, not yet planned

- What the agent did in a turn on the task's page. The deployment keeps it and serves it (`GET /trajectories`); the page does not read it yet.
- A shell in a sandbox and a forge for pull requests at the worker, and an agent at the reviewer. Tinderbox has no plugin for an MCP server's tools yet.
- A decision model that classifies a task before anyone starts it.
- Planning as a protocol.
- Kindling as one of its own projects.
