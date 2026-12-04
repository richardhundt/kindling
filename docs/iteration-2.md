# Iteration 2: an agent works, the people see everything, and a project's material is in the knowledge base

**Status, 2026-12-04:** scoped by Claude on Richard's word ("Start Kindling iteration 2"), and built the same day; what was checked is in the README. Richard has not read it. What is in and what is out is Claude's reading of what he said, and his to change.

What Richard said that this iteration follows:

- "I thought an operator would be viewing the UI and the agents are just workers within it. They never see the UI or access the stream."
- "It also lets us use the ontology for modeling the projects being built - tinderbox itself has a YAML file describing the primitives and for large projects with lots of reference material the knowledge base could be useful."

Since iteration 1, Tinderbox changed in four ways that matter here. Read them before anything else:

| What | Where |
|---|---|
| To operate takes scopes on the runtime's own nouns, and a role of a protocol can hold them too | `docs/gate.md`, "Two kinds of noun"; `docs/runtime.md`, operating by scopes |
| A charter becomes a protocol document by a command | `docs/runtime.md`, "From a charter to a protocol document" |
| The form of a filled template is written down | `docs/runtime.md`, beside `POST /messages` |
| A quoted value is read in a list's condition | `docs/knowledge.md`, FIND-9 |

## The story

1. Oscar, the operator, puts a project's makeup into the knowledge base from a file: its components, and the reference documents of each. The first project is Tinderbox itself, from `docs/contributing/architecture/primitives.yaml` and the documents that it names.
2. Olga signs in as the lead and opens the project: its components, and what is written about each.
3. She adds a task about a component, and assigns it.
4. The worker is an **agent**. It reads the task's component and its documents through the knowledge tools, and reports a patch. There is still no shell: a patch is a text that says what would change, where, and on which document that rests.
5. Rita reviews, as in iteration 1: she takes the patch or sends it back.
6. Olga's page and Rita's page follow every message of every task as it happens, from the stream alone. Nothing looks again every two seconds.
7. When the worker's turn fails for good, it is parked. Olga sees on the task's page that it is parked and why. Oscar releases it.

## What is in

| Part | What |
|---|---|
| The people see everything | The lead and the reviewer stay roles of `Work`, and are granted `runtime.log:read`, so each gets every entry of the stream. The lead is granted `runtime.parked:read` too. To release a parked turn and to retry or rewind a consumer stay the operator's. The detour of friction 003 goes: no timer in the page. |
| The worker as an agent | The plugin `agent` at `Work/worker`, with the plugin `knowledge-tools` for it, and prompts of Kindling's own where Tinderbox lets a deployment replace them. Its grants let it read the project, the task, the components and the documents, and nothing else. |
| Two deployments from one root | `tinderbox.yml` keeps the worker as the function of iteration 1: it is what the tests run. The agent is laid over it by a **named** patch. See "The model" below. |
| A project's makeup | The ontology gets what a project is made of and its reference material: a component, a document (kept so that an agent can find and read a part of one, not only the whole), which project a component is part of, which component a document describes, which component a task is about. The names are yours. |
| The import | A command of Kindling's that reads a file of the form of `primitives.yaml` and writes the components and documents of a project. It is outside the deployment, and writes through the HTTP surface as a principal that holds the scopes for it. Run twice, it changes nothing the second time. |
| The page | A project's page: its components and their documents. A task says which component it is about. A task's page shows every message from the stream, and a parked turn with its reason. |
| What iteration 1 left | `protocols/compile.py` goes: the document is made by Tinderbox's command, and the test that holds the charter and the document the same uses it. The README's commands are the ones that were run. |

## What is out, and comes later

- A shell, a sandbox, git, a forge, tools from an MCP server.
- An agent at the reviewer. A decision model at any role.
- Planning as a protocol: projects, tasks and links are still written to the knowledge base directly.
- A consumer plugin of Kindling's own with a stream of its own.
- Kindling as one of its own projects.
- A change to the protocol `Work`, unless the story cannot be told without one. If so, say why in your report.

## The model

**You call no model endpoint, in a test or by hand, and you start no deployment that could.** The run against a model is Claude's, after your report.

- The root file names no model and no endpoint. The patch that lays the agent over the worker is given by name on the command line, and is not called `tinderbox.patch.yml`: a file of that name beside the root is read without being named (`firebox/docs/kernel.md`, "Patches"), and a test would then run the agent.
- The address of the endpoint and the name of the model are not in a file that git keeps. Take them from the environment if the plugin lets a deployment do that; if it does not, from a patch that `.gitignore` names, with an example file beside it that has neither. Whichever it is, that is a note if it was not easy.
- A test of the agent, if the documents give a way to stand Pydantic AI's function model where the endpoint would be: the agent reads the task's component through the knowledge tools and reports a patch. If a deployment cannot be given such a model, that is a note, and the test is of what can be reached without one.

## Done means

- [ ] From an empty directory: `setup.sh`, the kernel's `run` on the root file, and the import of Tinderbox as a project, each as the README writes it.
- [ ] The story's steps 1 to 3 and 5 to 7 run as tests over HTTP against the deployment with the function at the worker. Step 7 has a test: a worker that fails, a parked turn that the lead reads and cannot release, and the operator's release.
- [ ] The lead's stream and the reviewer's stream each carry every message of a task, and a test holds it. The page has no timer for it.
- [ ] The deployment with the agent's patch is planned by the kernel (`plan`) without an error and without a request to any model. If a test of the agent without an endpoint was possible, it passes.
- [ ] The import is held by a test: the components and documents of a small project file, twice, with the same result.
- [ ] Kindling's tests pass, pyright finds nothing in `apps/kindling`, and the page builds.
- [ ] Each finding has its note in `docs/friction/`, numbered from 007, and each detour in the source names its note. The table in `docs/friction/README.md` has a row for each new note, with its last column left empty.
- [ ] `README.md` says what is built now and how to run it, in the commands that were run, with the agent's deployment as a separate step that names what has to be given.
