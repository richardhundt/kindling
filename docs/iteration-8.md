# Iteration 8: each ask that runs commands has a container of its own, and Kindling limits how many run

**Status, 2026-12-06:** built by the builder on Richard's word ("Yes, build it"), with no blocker and with notes 034 and 035. Claude's review then found and mended one defect: see "Found in review". The README says what is built; where it differs from this shape, "What was built differently" below lists it. No model has been given the tool.

**Before it was built:** the shape, written by Claude on Richard's word ("Show me the same of Kindling's container for each ask", which Claude read as "the shape"). The choices that are his are in the last section.

Iteration 7 confined a command with macOS's `sandbox-exec`. This iteration replaces that with a Docker container that bounds memory, processes and processor time. It is also the first use of asks at the same time ([Tinderbox's runtime.md](../../../docs/runtime.md), "Asks at the same time"): two workers work side by side, each in its own container, and Kindling's own plugin holds a third until a container is free.

## What Richard said that this iteration follows

- On the sandbox, 2026-12-05: "I started with seatbelt for `knap` and then ended up with a docker container for the shell MCP. I think that's a better solution. That way we can bound the resources a worker can use (e.g. that way deep recursion doesn't take down the host)."
- On a limit, the same day: "I'd like some concurrency control so that I can limit the number of task running at the same time. [...] I don't have kubernetes installed, so we may have to do that in user space."
- On whose concern a limit is: "the choices are driven by *downstream concerns*. Tinderbox cannot know that the concurrency influences container scheduling in docker."

## The story

1. Olga assigns three tasks. The deployment allows two containers.
2. The workers of the first two tasks are asked at once. Before each ask, Kindling starts a container for it. The third ask waits; `runtime.open()` lists it with `begun: false`.
3. A worker's `run` tool runs each command in that ask's container. The command sees the task's workspace and nothing else of the machine. It has no network, and a limit on memory, processes and processors.
4. A command that allocates without end is killed inside its container. The other worker and the machine go on.
5. The first worker reports its patch. Its container is removed, and the third worker's ask begins in a new one.
6. The workshop seals the patch and runs the project's check, also in a container, which counts toward the two.

## One container for each ask

| Moment | What Kindling does |
|---|---|
| Before an ask that runs commands | The workshop's listener of `Asking` takes a slot, waiting when none is free. It then starts a container and goes on to the actor. Two kinds of ask run commands: each ask of the worker, and each ask of the workshop that seals a patch of a project with a check. |
| A call of `run` | Kindling's MCP server runs the command in the container of the calling task with `docker exec`. It finds the container by its name, which is made from the deployment's workspaces directory and the task's id. |
| The ask ends, fails or is cancelled | The listener removes the container with every process in it, and gives the slot back. |
| The deployment starts | It removes each container that carries its own label: what a killed deployment left behind. It touches no other container. |

The workspace is a directory on the host, so it outlives the container. A second ask of the same task gets a new container on the same workspace.

**The limit is Kindling's plugin, not `ask-limits`.** The slot and the container belong together: an ask must not begin without its container, and a container must not exist without a slot. The listener uses `tinderbox.limits.Slots` for the counting.

## What a container is given, and what it is denied

| Rule | Setting of the workshop's entry | Default |
|---|---|---|
| How many containers exist at once | `containers` | 2 |
| Memory, with no swap beyond it | `memory` | `1g` |
| Processes | `processes` | 256 |
| Processors | `processors` | 2 |
| The image | `image`, and `image` of one project | none: a deployment names it |
| Seconds for one command of the worker | `KINDLING_RUN_LIMIT` of the server, as now | 30 |
| Seconds for a check | `limit`, as now | 120 |

| Rule that has no setting | What |
|---|---|
| The network | None: `--network none`. |
| The filesystem | The image's files, read-only. A temporary directory in memory, with a size limit, which holds the command's home. |
| The workspace | Mounted to read and write, at the same path as on the host, because a git worktree records its absolute path. Its `.git` file is mounted read-only. |
| The project's repository | Mounted read-only at its host path, so that git in the container can read. No other directory of the host is mounted. |
| Privileges | Every capability dropped, no new privileges, and the user is the deployment's own user and not root. |
| The environment | A home, a temporary directory and the locale. Nothing of the deployment's environment. |
| Input | None. |
| Output | The cap of iteration 7: the end of a long output goes back. |

**The image is never pulled.** Kindling starts a container with `--pull never`. An image that is not on the machine fails the workshop's mount.

**It fails closed.** With no `docker` program, no daemon, or no image, the server has no `run` tool, and the workshop is not mounted when a project names a check. No setting runs a command outside a container.

**A container that cannot be started fails the ask, and the turn is asked again.** It is a transient failure, like a model endpoint that does not answer: the policy asks again, then parks the turn, and the operator is told.

## What goes away

- `kindling.sandbox`'s profile and everything of `sandbox-exec`. The module keeps `Ran` and the output cap, and gets a class that makes the `docker` commands, with one method for each rule above.
- The settings `data`, `readable` and `path` of the workshop, and the server's `KINDLING_DATA`, `KINDLING_READABLE` and `KINDLING_PATH`. A container sees no home directory and no data directory, so nothing has to be denied or named back.
- Friction note 032 (git and the directories above a denied repository) no longer applies.
- **Friction note 033 shrinks and stays open.** The container's settings are in the workshop's entry alone. The server still gets the workspaces directory and its time limit as variables.

## Questions to answer before anything else is built

| Question | How | If the answer is no |
|---|---|---|
| Does each limit hold on this machine: memory, processes, the network, the read-only filesystem, a write outside the workspace? | A test for each, as "What the tests may probe" allows | A `blocker` for that rule: say which |
| At a command's time limit, can every process in the container be ended while the container stays for the next command? | A test: `kill -KILL -1` from inside ends everything but the container's first process | End the container at the limit and start a new one for the ask; say what that costs in a note |
| Can Kindling's listener fail an ask as a transient failure, so that the policy asks again and then parks? | `docs/host.md`, "A turn that failed"; `ProtocolRuntime.policy` in `docs/runtime.md` | A note of the class `blocker`: an error of a listener would be a fault, which ends the run |
| Does a file that a command writes in the workspace belong to the deployment's user on the host? | A test | A note, and what the mount needs |
| Does a stop of the deployment leave no container behind, also when an ask is cancelled while it waits for a slot or while its actor works? | A test for each, against RUNTIME-16 | A defect of yours to mend |
| How long does a container take to start and to be removed? | Measure ten of each, and write the numbers in the README | Nothing: the numbers decide whether "for each ask" stays |

## What the tests may probe, and what they must not

- **Images:** only `python:3.13-slim` and `alpine:latest`, which are on this machine. Never pull, never build, never remove an image.
- **Containers:** a test creates only containers that carry its own label, and removes them when it ends. It never stops, removes or reads another container, network or volume.
- **A limit:** probed in a container that the test gave a small limit. For memory, a command that allocates a little more than 64 MB in a container of 64 MB. For processes, a fixed number of `sleep` commands, more than the limit. Never a loop that forks without end.
- **A denied write or read:** against a path that the test made, as in iteration 7.
- The daemon's settings, Docker Desktop's settings and the system's are not changed.

## What is in

| Part | What |
|---|---|
| `kindling.sandbox` | The container in place of the profile: start, run a command, remove, remove what was left behind, and whether the mechanism is there. |
| The workshop's listener | Slot, container, actor, removal, for the asks that run commands. The reset of the worker's workspace stays in it. |
| The tool `run` | `docker exec` into the ask's container. Its description for the model says what the container gives and denies. |
| The check | In a container of its own, under a slot. |
| Settings | Those of the tables above, in `tinderbox.yml` and `agent.yml`, with an image named in the examples. |
| `BRIEF.md` | The line "Do not touch Docker" becomes the rules of "What the tests may probe". |
| `README.md` | What the container gives and denies, the measured start time, and the risk that remains. |

## What is out

- A second layer inside the container. knap had bubblewrap there, which needed `SYS_ADMIN` and an unconfined seccomp profile on the container.
- An image of Kindling's own. A project's toolchain is in the image that the deployment names.
- A setting that opens the network.
- `Work` as one pass with `passes` and `turns`, and an agent as reviewer: the iterations after this one.
- A run against a model. That is Claude's to do by hand, on Richard's word.

## Done means

- [ ] The six questions are answered, each by a test or a measurement that is named.
- [ ] A test: two workers work at the same time, each in its own container, and neither reads the other's workspace.
- [ ] A test: with `containers: 1`, the second ask waits with `begun: false`, begins when the first has ended, and at no moment are there two containers.
- [ ] A test for each rule of the two tables.
- [ ] A test: a command over its memory limit is killed, the model is told, and the next command of the same ask runs.
- [ ] A test: after each ask, and after a stop, no container with the deployment's label is left. A container that a killed deployment left is removed at the next start.
- [ ] A test: a check runs in a container and its result is `passed`, `failed` or `none`, as before.
- [ ] A test: with the mechanism reported as missing, the server has no `run` tool. The test does this by a subclass.
- [ ] Nothing of `sandbox-exec` is left in Kindling.
- [ ] Kindling's tests pass and pyright finds nothing in `apps/kindling`.
- [ ] Each finding has its note in `docs/friction/`, numbered from 034. The rows of 032 and 033 say what became of them.

## The risk that remains

- **The containers share one kernel,** the one of Docker Desktop's virtual machine. A container is a strong boundary against accident and against the obvious, and it is not a second machine.
- **The sum is not checked.** `containers` times `memory` must fit the virtual machine, which has 12.5 GB here and is shared with other services.
- **The workspace's disk is not bounded.** A command can fill the workspace until the host's disk is full.
- **What a command writes is read on the host,** by the server's file tools, the workshop's commit and the reviewer's patch, as in iteration 7.
- **Every branch of the project is readable.** The repository is mounted whole, so a worker can read the commits of another task of the same project.
- **What a command reads can leave through the model,** as before.
- **The deployment can start any container.** Whoever can change the deployment's settings can mount any path.

## What was built differently

| In the shape | As built | Why |
|---|---|---|
| The listener starts every container. | The listener starts the worker's container. For a check, the listener takes the slot and the workshop's actor starts the container. | The check's worktree at the sealed commit is made inside the turn, so it does not exist before the ask begins. |
| A process that a command leaves running lives until the ask ends. | It does, unless a later command reaches its time limit or cannot start because the container is full. Then every process but the container's first is ended. | At a time limit Kindling cannot tell the command's processes from earlier ones. A full container must be emptied before any command can start. |
| No setting for the `docker` program | `docker` on the workshop's entry and `KINDLING_DOCKER` for the server | The program is not on the `PATH` of a plain shell on this machine. |
| A transient failure by the policy | Kindling names its own subclass of Tinderbox's runtime plugin, `kindling.runtime:FactoryRuntime`, whose `policy` adds `ContainerNotStarted`. | It is the only seam, and only the plugin's docstring names it (notes 034 and 035). |
| An image named in `tinderbox.yml` | Named in `repositories.example.yml` and in the tests' patch. With no image, no container is made and `run` refuses. | An image is this machine's own. |
| The size of the temporary directory is not said | 128 MB, fixed; it is the home too | A user with no entry in the image's password file would otherwise get `/` as its home. |

## Found in review

Claude's review ran Kindling's whole suite (56 passed), compared Docker's containers and images with a list taken before the build (the same), asked Docker what a container was given (it matches the tables above), and probed one thing in a container of its own label:

| Probe | Result | What was done |
|---|---|---|
| A command writes a line of the form that carried its exit status, and exits with 7 | Kindling recorded status 0, on both images. The status was a line that a wrapper shell wrote to the standard error of the `docker exec`, and the command reached that stream through `/proc/<parent>/fd/`. So a project's check, which runs code that the worker wrote, could come back as `passed` when it failed. | The status is now the exit code of `docker exec` itself. The wrapper writes one line before the command starts, which says only that the command was started, and then replaces itself with the command's shell, so no process holds that stream afterwards. The count of processes killed for memory is read in a `docker exec` of its own. A test forges the old line through every stream it can find and still gets 7. |

## The choices in this shape that are Richard's

| Choice of Claude's | The other way | What it costs |
|---|---|---|
| **A container for each ask,** started by the listener and removed at the ask's end. | One for each command: nothing survives a command, and a time limit is simply the container's end. Or knap's one long-lived container for all tasks. | About a second at each ask, to be measured. In return a worker can start a program in one command and use it in the next, and each ask has limits of its own. |
| **A process that a command leaves running lives until the ask ends.** | End every process after each command, as iteration 7 did. | A worker can leave something behind that uses its container's memory. It cannot leave the container. |
| **No `sandbox-exec` and no bubblewrap:** the container is the only layer. | Keep the profile around `docker`, or add bubblewrap inside. | One layer. In return Kindling's shell is no longer bound to macOS. |
| **The check takes a slot too.** | Only workers count. | A check can wait behind two workers. In return `containers` bounds the memory in use. |
| **The repository is mounted read-only.** | Mount only the workspace: git does not work in the container, and the worker reads no other branch. | See "The risk that remains". The tool `changes` runs on the host in both cases. |
| **Defaults of 2 containers, 1 GB, 256 processes, 2 processors.** | Yours to name. | With the defaults a deployment uses at most 2 GB of the virtual machine. |
| **Friction 033 is not mended here.** | Mend it now, by having Kindling's own plugin start the server. | Two values are still given as variables. Mend it before a model gets the tool. |
