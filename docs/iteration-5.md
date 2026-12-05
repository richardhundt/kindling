# Iteration 5: the worker changes files in a workspace of its task, and the reviewer takes the patch

**Status, 2026-12-05:** scoped by Claude on Richard's word ("Continue with Kindling's next iteration"), with the theme chosen by him the same day ("Worker changes files"). The build is started on his word of the same day ("Yes, build both"). Tinderbox's `mcp` plugin, which this iteration needs, is built ([docs/mcp.md](../../../docs/mcp.md)). What is in and what is out are Claude's reading and his to change. The choices that are his are in the last section.

What Richard said that this iteration follows:

- On tools, 2026-12-05: "the 2-phase thing guards the write-model read-model separation for the protocol and knowledge base interaction. It doesn't preclude skills which have side effects outside of that context."
- On the way to give an agent such tools: "The escape hatch with MCPs gives you a way to give agents tools which do other things outside of the knowledge base. In `knap` these ran shells in docker containers which were additionally sandboxed with bubblewrap and git worktrees."
- On where Kindling is going, 2026-12-03: "at some point kindling can be building itself".

Until now the worker has only read: it has the knowledge tools, and its patch is a text that the model types. Iterations 3 and 4 both left "the worker changes files" for later.

## The story

1. Oscar gives a project a repository: a git repository on the machine, named in the deployment's settings.
2. Olga assigns a task about a component. The task gets a workspace: a git worktree of the project's repository, on a branch of its own.
3. The worker's agent lists, reads and writes files with the tools of an MCP server. Each call reaches the workspace of its own task. A path outside the workspace is refused.
4. The worker reports. Its message carries its own summary. The patch is the difference between the workspace and the commit that it began from, and Rita reads that difference on the page.
5. Rita sends the patch back, and the worker goes on in the same workspace. Or Rita takes it, and the change is merged into the project's branch.
6. Two tasks that are worked at the same time do not see each other's files.

## What is in

| Part | What |
|---|---|
| An MCP server of Kindling's own | `kindling.shell`, a process that the `mcp` entry starts. Its tools are files and git, confined to one task's workspace: list the files, read a file, write a file, and show what changed so far. It has no tool that runs a command. |
| Which task a call belongs to | The server reads it from the call's `_meta`, where Tinderbox's `mcp` plugin puts the turn's protocol, role and keys. No tool has a task id among its arguments. |
| A workspace for each task | A git worktree under the data directory, on a branch that is named after the task. It is made when the task is assigned, and it stays until the task has ended. |
| A plugin of Kindling's own that follows the log | It makes the workspace when it sees `Assign`, and merges the task's branch into the project's branch when it sees a `Take`. It is a consumer of the log, as the bridge is (`Runtime.attach`). |
| The patch | The difference between the workspace and the commit that it began from, computed with git. A route of the plugin gives it to who may read the task, and the page shows it to the reviewer. |
| The deployment | The `mcp` entry is in `agent.yml`, beside the agents. The root file keeps the function at the worker, which changes no file. |
| Tests | An agent with a model of the tests writes a file through the server and reports. The tests make their repositories in temporary directories. |

**What is installed.** `_venv` has the MCP client and `fastmcp` 4.2.7 (Apache-2.0), which the server is written with. Install no other Python package. Kindling's `pyproject.toml` names what it needs: `tinderbox[mcp]` and `fastmcp`.

**Two things about the `mcp` entry that are easy to miss** (`docs/mcp.md`, the table of the plugin and MCP-7): the entry names a Python server by `module:`, and a server that the plugin starts does not inherit the deployment's environment. What the server needs, such as the data directory, is given to it under `env:`.

**Read first:** Tinderbox's `docs/mcp.md`, `docs/tools.md` (the rule is about the knowledge base), `docs/runtime.md` ("The consumers of the log"), and `docs/trajectory.md`.

## Questions to answer before the page is touched

| Question | Where to read | If the answer is no |
|---|---|---|
| Does a call carry the task's key in `_meta`, also when two tasks are worked at once? | `docs/mcp.md`, MCP-3 | A `blocker` |
| Can a plugin of a deployment's own follow the log from where it left off, and is it asked again for an entry that it failed to apply? | `docs/runtime.md`, `docs/bridge.md` | A `blocker` |
| Is a call of an MCP tool kept in the turn's trajectory, with its arguments and its result? | `docs/trajectory.md` | A note |
| When a turn fails and is asked again, what does the worker find in its workspace? | `docs/actors.md`, `docs/host.md` | A note, and what the server does about it |
| In the step where the model decides, are the server's tools closed, as the knowledge tools are? | `docs/actors.md` | A note |

## What is out, and comes later

- **A tool that runs a command.** A shell needs a sandbox, as in knap: `sandbox-exec` on macOS, bubblewrap on Linux, and a server that refuses to start without one. That is the next iteration. Without a shell the worker cannot run the project's tests.
- **Docker.** Not in this iteration, and not on this machine.
- **A taken patch that is loaded into the running factory.** Kindling changing itself with firebox's `hmr` plugin was the last step of the theme as first proposed. It needs a change first: a `function` entry names its function as text, so the reloader does not see that the entry depends on the function's module.
- A forge and pull requests. An agent at the reviewer. The network for the worker.
- A change to `Work` or `Plan`: the messages stay as they are.

## What the builder must not do

- **Never run a git command that changes a repository other than one that the builder made** in a temporary directory or under `apps/kindling/.data/`. In particular, no commit, branch or worktree in the checkout that Kindling lives in.
- **Never point a project's repository at that checkout,** in a test, in `setup.sh`, or by hand.
- **Call no model endpoint,** in a test or by hand. The tests use a model of the tests.
- Write only under `apps/kindling/`, as before.

## Done means

- [ ] The five questions are answered, each with where the answer was read.
- [ ] `python -m kindling.shell` is an MCP server, and the deployment with `agent.yml` starts it through the `mcp` entry.
- [ ] A test: an agent with a model of the tests writes a file through the server, and the file is in the workspace of its task and nowhere else.
- [ ] A test: a path that leaves the workspace is refused, and the model sees the refusal.
- [ ] A test: two tasks are assigned, each agent writes a file of the same name, and each workspace has its own.
- [ ] A test: the reviewer reads the patch over HTTP, and the lead of another protocol is refused.
- [ ] A test: after `Take`, the project's branch has the change. After a patch that is sent back, the worker's next turn finds its earlier files.
- [ ] The page shows the patch to the reviewer. It builds, and its type check finds nothing.
- [ ] Kindling's tests pass and pyright finds nothing in `apps/kindling`.
- [ ] Each finding has its note in `docs/friction/`, numbered from 023, and the table in `docs/friction/README.md` has a row for each.
- [ ] `README.md` says what is built now and how to run it, in the commands that were run.

## The choices in this scope that are Richard's

| Choice of Claude's | The other way | What it costs |
|---|---|---|
| **Files and git, and no shell.** | A tool that runs a command, in a sandbox as in knap. | The worker changes files and cannot build or test them. The sandbox is a piece of its own, and I would rather build it as the whole of the next iteration. |
| The MCP server is Kindling's own. | An MCP server for files that already exists. | About 200 lines. A server of our own can find the task's workspace from `_meta`, and a general one cannot. |
| A workspace is a git worktree. | A copy of the component's files. | The project must be a git repository. The patch, the branch and the merge then come from git. |
| A `Take` merges the task's branch into the project's branch. | A `Take` only records that the patch was taken. | The factory writes into the project's repository. That repository is one that Oscar names for it. |
| The `mcp` plugin is a piece of Tinderbox. | Kindling writes it itself first. | Claude builds it in Tinderbox before the builder starts, after Richard's word on its shape. |
| The step with `hmr` is left out. | Keep it, and change firebox's reloader first. | "Kindling changes itself" waits for a later iteration. |
