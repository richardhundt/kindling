# Iteration 4: the operator sees the parts of the factory, a failed part is restarted, and a part changes while the factory runs

**Built, 2026-12-05,** by the builder, with notes 019 to 022. The same day Tinderbox's runtime was changed to take a filler at any time, so the part that fails in step 2 is now `worker`, alone, and step 4 corrects only its entry. The table of the notes says what came of each ([friction](friction/README.md)).

**Status, 2026-12-05:** scoped by Claude on Richard's word ("let's get back to building kindling"), and the theme accepted by him the same day ("Yes, this theme"). The build is started on that word. The theme, what is in and what is out are Claude's reading and his to change. The choices that are his are in the last section, and the first of them is the theme itself.

What Richard said that this iteration follows:

- On the kernel's lifecycle, 2026-12-04: "That sounds a lot like a control plane (e.g. k8s) registering runnable resources at runtime."
- On supervision, 2026-12-04: "Plug it in once and you get supervision everywhere and all you do is decide a policy."
- On what Tinderbox is for: "a lego box of components and a well designed plugin system to assemble the building blocks", and "Kindling is there to demonstrate what this feels like".

Iteration 3 left one choice open: "No plugin of Kindling's own, though the kernel now has events and groups." This iteration takes the other side of it.

Since iteration 3, the kernel changed. Read these before anything else:

| What | Where |
|---|---|
| The kernel can add, remove and replace a plugin while it runs, and it mounts the plugins that depend on a changed plugin again. Each plugin has a state: `pending`, `active` or `failed`. | firebox's `docs/kernel.md`, "Changing a running group" |
| `Group.apply` makes a new set of plugins the plugins of a running group. `python -m firebox run` applies the deployment file again when it receives `SIGHUP`. | The same section |
| The kernel fires `PluginChanged`, `PluginRemoved` and `PluginFailed`. A task that ends with an error fails its plugin. The `supervisor` plugin restarts failed plugins by a policy. | firebox's `docs/kernel.md`, "Failures and supervision" |
| A plugin reaches the group that it is in through `ctx.home`, and `Group.states()` reports each plugin's state. | firebox's `docs/kernel.md`, "A plugin and its context" |
| Tinderbox requires firebox 0.3 and uses none of this itself. The web server serves the app as it is at each request. | `docs/plugins.md`: the status, PLUGIN-5, and the first two entries of "Known limits" |

**What Tinderbox changed first.** A hand run showed that the web server built the app once, so a route plugin that the kernel replaced did not reach the served app. Steps 2 to 4 below restart parts that route plugins depend on. On Richard's "Yes, this theme", Claude changed Tinderbox before the build: the web server now serves the app as it is at each request (`docs/plugins.md`, PLUGIN-5). Only a plugin that adds routes is tested under a change. A change to the runtime, a filler or the bridge while they run is not tested: the questions of "Find out first" are about those.

## The story

1. Oscar, the operator, opens a page of his own. It lists each part of the deployment: its id, what it is, and its state.
2. The function at the worker is broken: it raises on every turn. Olga assigns a task. The part that fails is restarted by the supervisor, and Oscar's page shows each restart as it happens.
3. After three restarts within a minute the supervisor gives up and leaves the part failed. Oscar's page shows which part failed and with which error. Olga's page still answers: she reads the board, and the task that she assigned waits.
4. Oscar corrects the deployment file and sends the process a hangup signal. The kernel replaces the part that changed. Oscar's page shows it active again, and the waiting task is taken up and reaches its outcome.
5. Nobody starts the deployment again in steps 2 to 4, and Olga does not sign in again.

## What is in

| Part | What |
|---|---|
| A plugin of Kindling's own | `kindling.parts:Parts` in `src/kindling/`, named in `tinderbox.yml`. It is Kindling's first plugin. It reads the states of the plugins beside it through `ctx.home`, and it listens to `PluginChanged`, `PluginRemoved` and `PluginFailed`. |
| The operator's routes | The plugin adds two routes to the app: the list of the parts with their states, and a stream of the changes from a given place on. Both are for a caller who holds a scope that the operator is granted in `setup.sh`. The list has what a failed part failed with: the error's class and its message, and no traceback. |
| The operator's page | A page for the role `operator`: each part with its id, its class and its state; a failed part with its error; each change as it arrives on the stream. No timer. The elements use Lit's decorators. |
| A supervisor | One entry `supervisor` in `tinderbox.yml`, with the policy written out: `restarts: 3`, `within: 60`, and `give_up: leave`, so that the HTTP surface stays up when a part is given up. |
| A broken worker, for the tests | A second function beside `kindling.worker:worker` that raises an error which the retry policy does not name as a failed turn. A test's deployment puts it at the worker through a patch. |
| A change while it runs | A test's deployment is started from a copy of the deployment files. The test rewrites the copy and sends `SIGHUP` to the process. The README says how an operator does the same by hand. |

**Find out first, before anything is built on it.** Write each answer down with where you read it. The table says what to do when the answer is no.

| Question | Where the answer should be | If it is no |
|---|---|---|
| Can a deployment's own plugin guard a route with a scope of its own, which `setup.sh` grants to the operator? | `docs/gate.md`, `docs/server.md` | A note, and guard the route with a scope that the operator holds already |
| Which part fails when a function at a role raises: the part of the function, or the part `runtime`? Which parts does the kernel then mount again? | `docs/host.md`, `docs/runtime.md`, firebox's "Failures and supervision" | Not a yes or no: write down what you found, since steps 2 to 4 are told with it |
| While a part is failed or is being replaced, does a turn of its role wait and get asked afterwards? It must not be lost, and it must not be parked as a failed turn. | `docs/host.md`, `docs/runtime.md` | A `blocker` |
| After the kernel restarted or replaced a part, do the routes of `Parts` still answer, and do Olga's routes reach the part that is mounted now? | `docs/plugins.md`, "Known limits" | A `blocker` |
| Does Olga's session hold after step 4, and does her page's stream come back by itself? | `docs/server.md`, "For a page in a browser" | A note, and what the page does instead |

## What is out, and comes later

- **The worker changes files.** A workspace, a shell, a sandbox, git, a forge, tools from an MCP server. This is the other theme that this iteration could have had (the last section).
- **A project as a group of its own,** mounted while the factory runs, with its own log and its own app under a path. This iteration finds out whether the kernel's changes work under Tinderbox's plugins at all. That step builds on the answer.
- **A change over HTTP.** Nothing that a caller sends changes the deployment: the operator edits the file and sends the signal.
- **A service made for each consumer, `ctx.intercept` and the event `Providing`.** Nothing in the story needs them.
- An agent at the reviewer. A decision model at any role. A change to `Work` or `Plan`.
- What a page reads of one enactment (friction 012), one sign-in for two roles (016), and what `compile` says of a protocol that does not complete (017).

## The model

**You call no model endpoint, in a test or by hand.** The root file names no model, and this iteration needs none: the broken part is a function. You may start the deployment of the root file by hand, on port 8765, to try the signal and to see the page. Do not start one with `agent.yml`.

## Done means

- [ ] The five questions above are answered, each with where the answer was read, before the page is touched.
- [ ] `Parts` is a plugin in `src/kindling/`, named in `tinderbox.yml`, and `python -m firebox plan` lists it.
- [ ] A test reads the list of the parts over HTTP as the operator, and is refused as the lead.
- [ ] Steps 2 and 3 run as a test over HTTP with the broken function at the worker: the restarts arrive on the stream, the part ends as `failed` with the error's class, the lead still reads the board, and the assigned task has no outcome.
- [ ] Step 4 runs in the same test: the test rewrites the deployment file, sends `SIGHUP`, the part is `active`, and the task reaches its outcome. The process is the same one from the start of the test to its end.
- [ ] The page shows the operator's page and follows the stream. It has no timer. It builds, and its type check finds nothing.
- [ ] Kindling's tests pass and pyright finds nothing in `apps/kindling`.
- [ ] Each finding has its note in `docs/friction/`, numbered from 019, and each detour in the source names its note. The table in `docs/friction/README.md` has a row for each new note, with its last column left empty.
- [ ] `README.md` says what is built now and how to run it, in the commands that were run. The README's table of where a thing belongs has a row for the plugin.

## The choices in this scope that are Richard's

| Choice of Claude's | The other way | What it costs |
|---|---|---|
| **The theme: the operator runs the factory.** Kindling uses what firebox 0.2.0 and 0.3.0 added. | The worker changes files in a workspace, through tools that a plugin of Kindling's own offers to it. That is the step towards Kindling building itself. | The lead's and the worker's story does not move in this iteration. The other way leaves the kernel's new half with no application that uses it, and Tinderbox's plugins untried under it. |
| `give_up: leave`: a part that is given up stays failed and the rest runs. | `give_up: stop`, the supervisor's default: the run ends with the error. | A factory with a failed part keeps answering, so somebody has to look at the operator's page. With `stop`, steps 3 and 4 cannot be told. |
| The list of the parts is a route of Kindling's own plugin. | Tinderbox gets a plugin for it, and Kindling names it. | Kindling writes about 100 lines that a second application would write again. It shows what the seam is like from outside first. |
| The operator changes the deployment by the file and the signal. | A route that applies a change. | The operator needs a shell on the machine. Nothing over HTTP can change what is mounted. |
| A project stays an entity of one knowledge base. | Each project is a group that a plugin mounts while the factory runs. | Tenancy is not tried. It needs the answers to this iteration's questions first. |
