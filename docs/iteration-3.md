# Iteration 3: the lead asks for a plan, an agent proposes it, and the page shows what an agent did

**Status, 2026-12-04:** scoped by Claude on Richard's word ("Scope Kindling iteration 3"). Not built: the build starts on his word. What is in and what is out is Claude's reading, and his to change; the choices that are his are in the last section.

What Richard said that this iteration follows:

- "I've noticed that the Lit elements in the UI don't use decorators. Pass on that they should."
- On what a task's history is: the application before this one "used the AG-UI features baked into `flint-platform` to get detailed trajectories (tool call, intermediate outputs, etc.)."
- On what Tinderbox is for: "a lego box of components and a well designed plugin system to assemble the building blocks", and "Kindling is there to demonstrate what this feels like".

Since iteration 2, Tinderbox changed in ways that matter here. Read them before anything else:

| What | Where |
|---|---|
| What an agent did inside a turn is kept beside the log and served: the runs of a turn, and a stream of their events | `docs/trajectory.md`, "Over HTTP" and "A page" |
| The kernel is `firebox`, a package of its own: `python -m firebox plan` and `run` | `docs/plugins.md`; firebox's `docs/kernel.md` |
| The plugins signal each other by typed events, and a plugin can mount a group of plugins | firebox's `docs/kernel.md`, "Events" and "Groups" |
| An entity is read by its route whatever its id has in it | `docs/server.md`, REST-13 |
| The forms that notes 010, 011, 013, 014 and 015 asked for are written down | `docs/friction/README.md`, the last column |
| Kindling's deployment names `trajectory` and `trajectory-routes`, and the lead, the reviewer and the operator hold `trajectory.events:read` | `tinderbox.yml`, `setup.sh` |

## The story

1. Olga, the lead, opens a project and asks for a plan of a goal: one sentence of what the project should be able to do.
2. The planner is an **agent**. It reads the project's components and their documents through the knowledge tools, and proposes tasks, one at a time: a title, a brief, and the component that the task is about. When it has no more to propose, it says so.
3. Olga sees each proposal as it arrives. She accepts it or declines it with a reason.
4. A task that she accepted is a task of the project: it is on the board, about its component, with no outcome. Nobody wrote it to the knowledge base by hand: it is there because the message is in the log.
5. She assigns it. The worker, the reviewer and the three passes are as they were.
6. On a task's page Olga and Rita see what the worker's agent did in each of its turns: each tool that it called, with what it asked and what came back, what it wrote, and how the turn ended. While the agent works, the page follows it as it happens. The plan's page shows the same of the planner.
7. The page's elements are written with Lit's decorators.

## What is in

| Part | What |
|---|---|
| The protocol `Plan` | A second protocol beside `Work`, between the lead and a planner. One enactment is one goal; each proposed task is a round of it, with a key of its own that the planner mints. A draft is below. The charter is compiled by Tinderbox's command, and a test holds the charter and its document the same, as for `Work`. |
| The planner as an agent | The plugin `agent` at `Plan/planner`, with `knowledge-tools` for it and prompts of Kindling's own. Its grants let it read the project, its components, their documents and sections, and the tasks that are there, and nothing else. It is in `agent.yml`. The root file has a function at the planner, as it has at the worker: it proposes a task for each component that the goal names, and finishes. That is what the tests of the story run. |
| An accepted task | The bridge makes the task from the lead's `Accept`: the entity with its title and brief, the link to its project, and the link to its component. The page does not write a task any more. |
| What stays written directly | A project (the operator's import makes it), and which task depends on which: the lead links those herself, as now. So she keeps `Task:write`, which a link from a task takes. |
| The plan's page | Ask for a plan; the proposals of a plan as they arrive, each with its component by name; accept and decline; whether the planner has finished. A proposal about a component that the project does not have is shown as such before she accepts it. |
| A trajectory on a page | For a turn of an agent, its runs and their events from `GET /trajectories`, and then the stream from the place after the last event. Tool calls with their arguments and results, the model's text, and the outcome. No timer. |
| The elements | `@customElement`, `@property`, `@state`; no `static properties`. `app.ts` may be cut into several elements where that makes each one plain, and not for its own sake. |

### A draft of `Plan`

Claude wrote this and Tinderbox's `compile` accepts it. Nothing has run it. The names are yours to change; the shape is the point: one entry key, a round key that the planner mints, and `Finish` closing the proposing.

```
protocol Plan {
  roles { lead: User; planner: Agent; }

  bindings {
    planId: String @key;
    projectId: String;
    goal: String;
    taskId: String @key;
    title: String;
    brief: String;
    componentId: String;
    acceptedBy: String;
    why: String;
    summary: String;
  }

  messages {
    lead -> planner.Ask      { out planId; out projectId; out goal; }
    planner -> lead.Propose  { in planId; in projectId; in goal; out taskId; out title; out brief; out componentId; nil summary; }
    lead -> planner.Accept   { in planId; in taskId; in projectId; in title; in brief; in componentId; out acceptedBy; nil why; }
    lead -> planner.Decline  { in planId; in taskId; in title; out why; nil acceptedBy; }
    planner -> lead.Finish   { in planId; in goal; out summary; }
  }
}
```

**Find out first, before anything is built on it:**

| Question | Where the answer should be | If it is no |
|---|---|---|
| Is the planner asked again after its own `Propose`, until `Finish`? | `docs/host.md`, DISP-6 | A `blocker` |
| Can an agent mint the key of a round, `taskId`? A decision model cannot (`docs/fillers.md`). | `docs/fillers.md` | A `blocker`: do not have the lead mint it instead |
| Does `Finish` end the proposing, as `nil summary` on `Propose` says it should? | flint-lang's specification | A `blocker` |
| Does the lead have a turn for each proposal, by both keys? | `docs/runtime.md`, `GET /turns` | A note, and what the page does instead |

## What is out, and comes later

- A shell, a sandbox, git, a forge, tools from an MCP server.
- An agent at the reviewer. A decision model at any role.
- A planner that proposes which task depends on which, and anything that holds readiness outside the page (friction 004).
- A plan that is revised: a declined proposal is declined, and the lead asks again with another goal.
- A plugin of Kindling's own, a listener of an event, a group. If the story cannot be told without one, say why in your report before you write it.
- What a page reads of one enactment (friction 012). The page still reads the log from its start. With two protocols that detour may grow: if it does, that is a note, and not a design.
- Kindling as one of its own projects.
- A change to the protocol `Work`.

## The model

**You call no model endpoint, in a test or by hand, and you start no deployment that could.** The run against a model is Claude's, after your report.

- The root file names no model. The planner's agent is in the named patch `agent.yml`, beside the worker's, and its model is in `model.yml`, which git does not keep.
- A test of the planner with the script's model in place of an endpoint, as `tests/scripted.py` does for the worker: it reads the project's components, proposes two tasks about two of them, and finishes.
- No file is called `tinderbox.patch.yml`: the kernel reads one beside the root without being named, and a test would then run an agent.

## Done means

- [ ] The four questions above are answered, each with where the answer was read, before the page or the bridge is touched.
- [ ] `Plan` is compiled by Tinderbox's command; a test holds the charter and its document the same.
- [ ] The story's steps 1 to 5 run as a test over HTTP with the function at the planner: a goal, two proposals, one accepted and one declined, the finish; the accepted task is in the knowledge base with its two links and the declined one is not; the accepted task is then assigned and taken through `Work`.
- [ ] A proposal about a component that is not there: a test says what happens when the lead accepts it, and the README says what an operator then sees.
- [ ] The agent at the planner, with the script's model in place of an endpoint, reads the project's components and proposes two tasks about two of them, and finishes: a test holds it.
- [ ] The trajectory of a turn of the planner and of a turn of the worker is read over HTTP in a test, by the lead and by the reviewer.
- [ ] The page shows the plan's page and a turn's trajectory, and follows a run that is open from the stream. It has no timer.
- [ ] No element has `static properties`. The page builds, and its type check finds nothing.
- [ ] Kindling's tests pass and pyright finds nothing in `apps/kindling`.
- [ ] Each finding has its note in `docs/friction/`, numbered from 016, and each detour in the source names its note. The table in `docs/friction/README.md` has a row for each new note, with its last column left empty.
- [ ] `README.md` says what is built now and how to run it, in the commands that were run.

## The choices in this scope that are Richard's

| Choice of Claude's | The other way | What it costs |
|---|---|---|
| Planning is one enactment for a goal, with a round for each proposed task. | One enactment for each task: the lead asks for one task, the planner drafts it. | Rounds and a key that an agent mints are new ground for Tinderbox: the first three questions above may each stop the build. The other way is sure to fit and plans nothing. |
| A task exists because the lead accepted it in `Plan`; the bridge writes it. | The page still writes tasks, and a plan only suggests. | A task cannot be added by hand any more: one task is a plan of one proposal. |
| Dependencies between tasks stay the lead's own links. | The planner proposes them. | The planner's proposals have no order. Friction 004 stays as it is. |
| No plugin of Kindling's own, though the kernel now has events and groups. | A listener, to try them from outside. | Today's kernel features are not tried by Kindling in this iteration. Nothing in the story needs one. |
| Friction 012 is left alone. | Decide first what a page reads of one enactment. | The page reads two protocols' entries from the start of the log. |
