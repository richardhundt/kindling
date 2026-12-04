# Kindling

A software factory built on [Tinderbox](../../README.md): tasks as a dependency graph, taken from assignment to an outcome by protocols, with agents, functions and people at the roles.

**Status, 2026-12-03:** iteration 1 ([docs/iteration-1.md](docs/iteration-1.md)) is built by Claude: the ontology, the protocol `Work`, the deployment file, the worker as a function, the page and the tests. The story runs as a test over HTTP, and was walked once by hand in a browser, one person after another: the lead added a project and a task and assigned it, the reviewer sent the first patch back and took the second, and the operator's page showed no parked turn and the bridge level with the log. Two people signed in at once have not been seen. What was awkward is in [docs/friction/](docs/friction/README.md). Richard has not reviewed it.

## Run it

Each command was run as it is written here, from the root of the checkout.

```bash
_venv/bin/pip install -e apps/kindling --no-deps -q

# Once: the knowledge base, the protocol's roles and grants, and three people.
# Each key is written to apps/kindling/.data/keys/<name>, and printed nowhere.
apps/kindling/setup.sh

# The deployment: the HTTP surface at http://localhost:8765 (its API at /docs).
_venv/bin/python -m tinderbox.kernel run apps/kindling/tinderbox.yml

# The page, in another shell: http://localhost:5188
cd apps/kindling/ui && pnpm install && pnpm exec vite
```

| Name | Role | Signs in to |
|---|---|---|
| `olga` | `Work/lead` | add projects and tasks, and assign a task that is ready |
| `rita` | `Work/reviewer` | take a patch, or send it back with what to fix |
| `oscar` | `operator` | see the parked turns and how far the bridge has come |

Sign in with the name and the key in its file. A browser keeps one cookie for `localhost`, so two people at once need two browsers, or a normal and a private window.

To start again from nothing, stop the deployment and delete `apps/kindling/.data/`.

The tests, pyright, and the page's types:

```bash
PYDANTIC_AI_NO_BANNER=1 _venv/bin/python -m pytest -q -p no:cacheprovider apps/kindling/tests
~/Projects/flint-platform/_venv/bin/pyright --pythonpath _venv/bin/python apps/kindling/src apps/kindling/tests apps/kindling/protocols
cd apps/kindling/ui && pnpm run build
```

The protocol document is made from its charter, and checked in: `_venv/bin/python apps/kindling/protocols/compile.py apps/kindling/protocols/work.charter`. A test holds the two the same.

## What is built

| Part | Where | What |
|---|---|---|
| The ontology | `ontology.json` | `Project`, `Task`; `of_project` (task to project), `depends_on` (task to task); the enumeration `Outcome` |
| The protocol | `protocols/work.charter`, `work.protocol.json` | `Work`: `Assign`, then up to three passes of `PatchN` and `TakeN` or `ReturnN`; after the third, `Take3` or `Drop`. Each ending binds `outcome` and goes to the lead. |
| The deployment | `tinderbox.yml` | Tinderbox's plugins only: log, state, runtime, the knowledge server, the bridge, the HTTP surface with `session` and `cors` |
| The worker | `src/kindling/worker.py` | A function at `Work/worker`, named by the `function` plugin; it answers each pass at once with a summary. Kindling has no plugin of its own yet. |
| The facts | `tinderbox.yml`, `bridge` | What each message says of its task: `assigned_by`, `patchN`, `fixN`, `outcome`. A task's state on the board is read from which of them are there. |
| Planning | the page | The lead writes projects, tasks and `depends_on` links to the knowledge base directly; they are not messages of a protocol. |
| The page | `ui/` | Sign in and out; a project's board; a task's page with what happened and what its reader may do now; the operator's parked turns and consumers. Live by the stream of the log, and by a look every two seconds while a task is in flight (friction 003). |
| Tests | `tests/` | The story, a second tab, the lead's stream, a blocked task, a page of another origin; each against the deployment, started by `setup.sh` and the kernel's command |

## What Richard said

- On the name: "I think 'kindling' is a nicer name for it: it's what lets you create something that grows."
- On what it is for: the application he had built on the platform (`~/Projects/agents/knap`) "used a broad range of features so I was looking for friction for building a non-trivial application backed by the platform. I want to do that as a demo application in this repo. It's less contrived than the examples."
- On the knowledge base: "It also lets us use the ontology for modeling the projects being built - tinderbox itself has a YAML file describing the primitives and for large projects with lots of reference material the knowledge base could be useful."
- On where it goes: "At some point kindling can be building itself, which would be interesting recursion."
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
  tinderbox.yml         the deployment
  ontology.json         the knowledge base's ontology
  setup.sh              makes the knowledge base, the grants and the principals under .data/
  protocols/            the charters and their protocol documents
  src/kindling/         Kindling's plugins
  ui/                   the page
  tests/
  docs/
    iteration-1.md      what the first iteration is
    friction/           one note for each finding
  BRIEF.md              the standing rules for whoever builds it
```

`protocols/compile.py` makes a charter's document (friction 001).

## Direction, not yet planned

- Agents at the worker and the reviewer, with a shell in a sandbox and a forge for pull requests. Tinderbox has no plugin for an MCP server's tools yet.
- A decision model that classifies a task before anyone starts it.
- The projects that Kindling builds, modelled in the knowledge base: what a project is made of, and its reference material.
- Kindling as one of its own projects.
