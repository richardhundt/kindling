# Iteration 6: a service role prepares the workspace, seals a patch and merges a take, and each failure is a message

**Status, 2026-12-05:** scoped by Claude on Richard's word ("Yes, rescope it"). Nothing is built. The build starts on his word. What is in and what is out are Claude's reading and his to change. The choices that are his are in the last section.

Iteration 5 gave the worker a workspace. It made the workspace, committed a patch and merged a take in a plugin that follows the log beside the protocol. This iteration moves those three effects into the protocol.

## Why

Iteration 5's note 024: the worker could be asked before the plugin had made its workspace. Claude proposed that a role's asks wait for a consumer. Richard, 2026-12-05, on that proposal: "do protocols risk stalling because of a consumer? If that's the case, then the liveness proof is a weak guarantee."

His rule, the same day:

- "in most cases when message B follows message A and information is needed at B, then that can be passed in-band. If you need to be able to read your writes out-of-band then you're racing, and should either do something at the time of A so that you can pass in a reference through to B, or pass through what you need so that B can initialize what you need."
- "Don't prepare something asynchronous in A and hope it's ready by the time B arrives."
- On a role that does the work and sends a message with the result: "It is also where service role types fit in. We designed this from the start to have oracles and other deterministic roles participate. They just need to be written - along with the protocol - to either never fail, or when they do to communicate failure via a protocol message, so everything stays in band."

Tinderbox's record 0001 says the same from the other side: "What an agent must be able to rely on is covered by the record of its role, which its turn carries."

## The story

1. Olga assigns a task. Her message goes to a new role of `Work`, the **workshop**, and carries the project's id.
2. The workshop makes the task's worktree and tells the worker that it is ready, with a reference to the workspace. The worker cannot report a patch before it has that reference, so the engine holds the worker back, and nothing else does.
3. Or the workshop cannot make it: the project has no repository, or the task's id cannot name a branch. It says so to Olga in a message, with the reason, and the task ends as not done.
4. The worker changes files and reports. Its message goes to the workshop, which commits what is in the workspace and passes the patch on to Rita with the commit's id.
5. Rita reads the difference up to that commit. She sends it back to the worker, or she takes it.
6. A take goes to the workshop, which merges the commit into the project's branch. It tells Olga that the task is done, with the merge's commit. Or the merge fails, on a conflict or because another branch is checked out, and the workshop tells Olga so, with the reason.

## What is in

| Part | What |
|---|---|
| The protocol `Work` | A fourth role, `workshop`, of the role type `Service`. Every message that needs a side effect goes through it: the assignment, each patch, each take. A send-back needs none and stays between the reviewer and the worker. |
| The workshop's messages | `Ready` with the workspace's reference, or `Unavailable` with a reason. For each pass: the sealed patch with its commit's id. After a take: `Merged` with the merge's commit, or `MergeFailed` with a reason. The names are yours to choose. |
| The workshop's actor | A plugin of Kindling's own, a subclass of Tinderbox's `RoleActor` (`docs/runtime.md`, "A kind of actor of your own"). Its settings are the directory of the workspaces and the repository of each project. It does the git work in its turn and then gives its message. |
| It never fails out of band | Each way the work can fail in the domain is a message of the protocol. Only a bug raises. What it does is safe to do twice: an ask that is repeated finds the worktree, the commit or the merge that is already there. |
| What the worker relies on | Its record: the workspace's reference comes with `Ready`. The MCP server still finds the task in `_meta`, and the workspace is there because `Ready` was sent. |
| What the reviewer relies on | Her record: the commit's id comes with the sealed patch. The patch's route gives the difference up to that commit. |
| An ask of the worker begins clean | Before each ask of the worker, the workspace is put back to its last commit (iteration 5's note 027). This runs in the path of the ask and finishes before the ask begins. |
| The page | The lead's assignment carries the project. The task's page shows the workshop's messages: ready or unavailable, each sealed patch, merged or failed. |
| Every path completes | `Work` ends by binding `outcome` on every path, the failures included. |

## What goes away

- `kindling.workspaces:Workspaces` as a consumer of the log: its place in the log, its set-aside list, its retry and rewind, and its hold on each ask of the worker.
- The role `workspaces` and its grants in `setup.sh`, if nothing else needs them: the workshop reads the project's id from the assignment and not from the knowledge base.
- Iteration 5's notes 024 and 026 close with this rework. Say so in the table when it is true.

## Questions to answer before the page is touched

| Question | Where to read | If the answer is no |
|---|---|---|
| Does the engine hold the worker back until `Ready` is in its record, with no other mechanism? | `docs/host.md`, `docs/actors.md`, flint-lang's rule that a message needs its inputs | A `blocker` |
| Does `python -m tinderbox.runtime compile` show that `Work` is safe, and how do you show that every path ends by binding `outcome`? | `docs/runtime.md`, "From a charter to a protocol document"; iteration 3's note 017 | If no tool says it: a test that walks each path, and a note |
| When the workshop's turn fails for a transient reason and is asked again, is what it already did found and reused? | Your own test | A defect of yours to mend |
| Can a plugin that is a `RoleActor` also add a route, or does the patch's route need a second plugin? | `docs/plugins.md`, `docs/runtime.md` | A note, and the second plugin |
| Is the role type `Service` anything more than a name to Tinderbox: is a service role asked, parked or shown differently? | `docs/host.md`, `docs/gate.md`, the returns desk's charter | A note |

## What is out

- A tool that runs a command, and its sandbox. That is still the next step after this one.
- A change to `Plan`.
- Interstitial commands in the log beside the protocol. Richard floated them and Claude answered; nothing of them is decided or built.
- A run against a model.

## What the builder must not do

As in iteration 5, unchanged: no git command that writes in a repository that the builder did not make, never the checkout that Kindling runs from as a project's repository, no model endpoint, and nothing written outside `apps/kindling/`.

## Done means

- [ ] The five questions are answered, each with where the answer was read.
- [ ] `Work` has the role `workshop`, compiles, and its document is the one that the deployment loads.
- [ ] A test: the worker's first turn comes after `Ready`, and its record has the workspace's reference.
- [ ] A test: a task of a project with no repository ends with the workshop's message to the lead, with the reason, and its `outcome` is bound.
- [ ] A test: the reviewer's record has the commit's id of each sealed patch, and the patch's route gives the difference up to it.
- [ ] A test: a take ends with `Merged` and the project's branch has the change. A take that cannot be merged ends with the failure's message and its reason, and the project's branch has not moved.
- [ ] A test: the workshop's actor, asked twice for the same turn, does its work once.
- [ ] A test: an ask of the worker that left files behind and failed is followed by an ask that finds the workspace at its last commit.
- [ ] No plugin of Kindling's follows the log, and no listener holds an ask until something else has caught up.
- [ ] The page shows the workshop's messages on the task's page. It builds, and its type check finds nothing.
- [ ] Kindling's tests pass and pyright finds nothing in `apps/kindling`.
- [ ] Each finding has its note in `docs/friction/`, numbered from 029. The rows of 024 and 026 say what became of them.
- [ ] `README.md` says what is built now, and its table of where a thing belongs has a row for work that a protocol depends on: a service role.

## The choices in this scope that are Richard's

| Choice of Claude's | The other way | What it costs |
|---|---|---|
| **All three effects go through the workshop:** prepare, seal a patch, merge. | Only the preparing is a role. The commit is made in the path of the worker's ask, just before its message is recorded, and the merge stays where it is. | Each pass has one message more, and `Work` grows from about ten messages to about twenty. In return every side effect of the factory has a sender, a message and a place in the record. |
| The worker's patch goes to the workshop, which passes it on. | The worker's patch goes to the reviewer directly, and the model types the commit's id that a tool returned. | The model never copies an id. The worker and the reviewer no longer speak to each other directly about a patch. |
| A failure of the domain ends the task as not done. | The lead may assign it again in the same enactment. | A task that could not be prepared is planned again as a new task. |
| The workspace is put back to its last commit before each ask of the worker. | Leave what a failed ask wrote, and tell the agent. | The files of a failed ask are lost. The agent has no memory of them in any case. |
| The reference to a workspace is the name of the task's branch. | A path on the disk. | The reviewer's record holds a name that means something in the project's repository, and no path of one machine. |
