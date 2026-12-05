# Kindling

A software factory built on [Tinderbox](../../README.md): tasks as a dependency graph, taken from assignment to an outcome by protocols, with agents, functions and people at the roles.

**Since iteration 4 was built, the same day:** Tinderbox's runtime takes an actor at any time, and an actor's fault is its own part's. So a broken worker now fails the part `worker` alone, the supervisor restarts that part alone, and the operator corrects the worker's entry and nothing else. Claude changed `tests/test_parts.py` and this file to say so; what the status below says of `runtime` is how it was when the builder ran it.

**Status, 2026-12-05, iteration 7:** built by Claude on iteration 6 ([docs/iteration-7.md](docs/iteration-7.md)): the worker runs commands in its task's workspace, confined, and the workshop runs the project's check on each sealed patch. Kindling's MCP server has a tool `run` (`shell_run` to the model), which runs a shell command in the workspace of the task whose turn calls it, under macOS's `sandbox-exec` with a profile that `kindling.sandbox` builds for that workspace ("The sandbox", below), and gives the exit status and the end of the output. On a machine without `sandbox-exec` the server has no `run`, and nothing runs a command unconfined. A project's check is a command that the deployment names beside the project's repository; the workshop runs it when it seals a patch, in a worktree of its own at the sealed commit, in the same sandbox, with its own time limit, and `SealedN` carries `checkN`: `passed`, `failed` (a check ended at its limit too) or `none`. The reviewer sees the result beside the patch, and reads the output over `GET /workspaces/{task}/check?commit=`. `Work` compiles, and its verdict still says safe and `completes: proved`. The five questions were answered first, each by a test: each rule of the profile holds on this machine (macOS 26.6), and a rule given later wins over an earlier one (`tests/test_sandbox.py`); git reads the worktree with the repository read only once the profile also allows the metadata of the denied directories above it (032); every process of a command, one put in the background too, has ended when the tool returns; a call of `run` is in the turn's trajectory with its command and output (`tests/test_commands.py`). The builder asked no model, ran through the sandbox only commands that the tests wrote, and probed only targets that the tests made. The page was built and its types checked; it was not seen in a browser. What was found is in [docs/friction/](docs/friction/README.md), 032 and 033. Richard has not reviewed it.

**Before, iteration 6:** built by Claude on iteration 5 ([docs/iteration-6.md](docs/iteration-6.md)): the three effects of iteration 5's plugin that followed the log, the workspace, the commit of each patch and the merge of a take, are in the protocol `Work` now. A fourth role, `workshop`, of the role type `Service`, is acted by Kindling's own actor, `kindling.workshop:Workshop`, a subclass of Tinderbox's `RoleActor`, in the root file. The lead's `Assign` goes to the workshop with the project's id; the workshop makes the task's worktree and sends the worker `Ready` with the branch's name, or tells the lead `Unavailable` with the reason. Each `PatchN` of the worker goes to the workshop, which commits it and passes it on to the reviewer as `SealedN` with the commit's id. A take names that commit and goes to the workshop, which merges it and tells the lead `Merged` with the merge's commit, or `MergeFailed` with the reason; a `Drop` goes to it too, and it ends the workspace with `Dropped`. Every way `Work` ends binds `outcome`, and the verdict says that it completes. Before each ask of the worker the workshop puts the task's workspace back to its last commit, in the path of the ask (`Asking`). The plugin `kindling.workspaces`, its place in the log, its hold on the worker's asks and the grants of its role `workspaces` are gone; notes 024 and 026 are closed by it. The five questions were answered first: the engine holds the worker back by the input `workspace` of each patch and nothing else (flint-lang's TPL-3, note 029); the compiler's verdict says `completes: proved`, and a test shows that it refutes a charter in which one ending does not bind `outcome`; a workshop's turn asked twice finds its worktree, its commit and its merge (a test of the actor on a host of the test's own); one plugin is the actor and adds the route (031); and `Service` is only a name to Tinderbox (030). `tests/test_workshop.py` runs the story with the shell's script at the worker and a repository that each test makes, a project with no repository, a take that conflicts, and an ask that fails after it wrote a file. The builder asked no model, and no git command reached a repository that it did not make. The page was built and its types checked; it was not seen in a browser. What was found is in [docs/friction/](docs/friction/README.md), 029 to 031. Richard has not reviewed it.

**Before, iteration 5:** built by Claude on iteration 4 ([docs/iteration-5.md](docs/iteration-5.md)): the worker's agent changes files in a workspace of its task. Kindling's MCP server, `kindling.shell`, lists, reads and writes the files of one task's workspace and shows what changed, and runs no command; Tinderbox's `mcp` plugin starts it and offers it to `Work/worker`, and the server finds the task in each call's `_meta`. A second plugin of Kindling's, `kindling.workspaces:Workspaces`, follows the log: a git worktree of the project's repository on the branch `kindling/<task>` at `Assign`, a commit at each patch, a merge into the project's branch at a take. The reviewer and the lead read the patch, the difference that git computes, over `GET /workspaces/{task}/patch` and on the task's page. Both are in `agent.yml`; the root file keeps the function at the worker. The five questions were answered first: each call carries its own task's keys (MCP-3); a plugin of the deployment's own can follow the log from its own place and be retried, but writes all of it itself (026); each MCP call is in the trajectory with its arguments and result; a turn asked again finds what the failed ask wrote (027); the tools are closed while the model decides (AGENT-6, and a test). The worker's ask waits for the workspaces, because the dispatcher does not (024). `tests/test_workspaces.py` runs it with a model of the tests and repositories that the tests make. Seen in a browser by the builder, as the reviewer, in a hand run with the shell's script at the worker and a repository under `.data/`: the task's page with the patch of two files and its added lines, the worker's run with each shell call, its arguments and result, and the closed write while it decided; "Take the patch", after which the repository's `main` had the merge commit `Take T-1` over `Patch1 of T-1`. After the take, the patch on the page did not say that the workspace had ended: the page reads it when it hears the take, and the plugin can end the workspace after that. "Read again" was not tried. That hand run did not end on an interrupt (028). Not seen in a browser: a patch sent back, the lead's page, the operator's consumers with `workspaces`. The builder asked no model, and no git command reached a repository that it did not make. What was awkward is in [docs/friction/](docs/friction/README.md), 023 to 028. Richard has not reviewed it.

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
# http://localhost:8765 (its API at /docs).  With no repository for a
# project, each of its tasks is Unavailable: give one as below,
# "The workspaces of the tasks".
_venv/bin/python -m firebox run apps/kindling/tinderbox.yml

# In another shell, while it runs: Tinderbox's makeup, as the operator.
# Run again, it says "nothing changed".
_venv/bin/python -m kindling.makeup docs/contributing/architecture/primitives.yaml --project tinderbox --name Tinderbox --key apps/kindling/.data/keys/oscar

# The page, in another shell: http://localhost:5188
cd apps/kindling/ui && pnpm install && pnpm exec vite
```

| Name | Role | Signs in to |
|---|---|---|
| `olga` | `Work/lead` | read a project's makeup; add projects; say which task depends on which; assign a task that is ready, to the workshop; follow every message of each task, what the worker's agent did, and see a parked turn and why |
| `olga` | `Plan/lead` | ask the planner for a plan of a goal; accept or decline each proposal; follow what the planner did |
| `rita` | `Work/reviewer` | take a sealed patch by its commit, or send it back with what to fix; follow every message of each task and what the agents did |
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

The workshop of `tinderbox.yml` makes a workspace for each assigned task when the deployment gives the task's project a repository: a git repository on this machine, by the project's id, in a patch of this machine's own. `agent.yml` adds the `mcp` entry `shell`, which starts Kindling's MCP server, `python -m kindling.shell`, for the worker's agent.

```bash
cp apps/kindling/repositories.example.yml apps/kindling/repositories.yml     # then the path of each project's repository
_venv/bin/python -m firebox run apps/kindling/tinderbox.yml --patch apps/kindling/agent.yml --patch apps/kindling/model.yml --patch apps/kindling/repositories.yml
```

| When | The message | What happens in the project's repository |
|---|---|---|
| The deployment starts | | Each repository must be the top of a git repository with its branch, and not the checkout that Kindling runs from; otherwise the workshop's part fails. |
| Olga assigns a task, of its project | `Assign`, to the workshop | |
| The workshop makes the workspace | `Ready`, to the worker, with `workspace`: the branch `kindling/<task>` | A worktree under `.data/workspaces/trees/<task>`, on that new branch from the project's branch. |
| Or it cannot: no repository for the project, a task id that names no branch, git refuses | `Unavailable`, to the lead, with `reason`; `outcome` is `not_done` | Nothing. |
| The worker's agent is asked | | Before each ask, the workspace is put back to its last commit: what a failed ask wrote is gone. |
| The worker's agent works | | It lists, reads and writes the files of its own task's workspace, and runs commands in it in the sandbox; a path outside is refused. |
| The worker reports | `PatchN`, to the workshop | |
| The workshop commits it, and checks it | `SealedN`, to the reviewer, with `commitN` and `checkN` | A commit `PatchN of <task>` on `kindling/<task>`; with nothing changed, the branch's last commit. Then the project's check, in a worktree at that commit under `.data/workspaces/checks/<task>/`, in the sandbox; the worktree is taken away and the output kept by the commit's id. |
| Rita reads the patch | | The task's page, under "The patch": the difference from the commit that the workspace began from up to the last sealed commit (`GET /workspaces/{task}/patch?commit=`), whether the project's check passed, and what it printed (`GET /workspaces/{task}/check?commit=`). |
| Rita sends it back | `ReturnN`, to the worker | The worker goes on in the same workspace, from the sealed commit. |
| Rita takes it | `TakeN`, to the workshop, with `taken`: the commit's id, which the page copies | |
| The workshop merges it | `Merged`, to the lead, with `merge`; `outcome` is `done` | The commit is merged into the project's branch, with `--no-ff`, in the repository's own working tree; the worktree is taken away and the branch stays. |
| Or it cannot: a conflict, another branch checked out, a commit not of the task | `MergeFailed`, to the lead, with `reason`; `outcome` is `not_done` | A merge that git began is aborted: the project's branch has not moved. The worktree is taken away. |
| Rita sends back the third patch | `Drop`, to the workshop, then `Dropped`, to the lead; `outcome` is `not_done` | The worktree is taken away; nothing is merged. |

Each turn of the workshop is safe to ask twice: a second ask finds the worktree, the commit, the check's result or the merge that the first made. A failure of the domain is one of the messages above; anything else that the workshop raises is a bug, which fails its part, and the supervisor restarts it.

Run here: the tests, with the shell's script at the worker and a repository that each test makes; `plan` with `agent.yml` and `model.example.yml` (a test). Not run here: `run` by hand, with a model or without.

### The sandbox

Every command of the worker's, and every project's check, runs as `sandbox-exec -p <profile> /bin/sh -c <command>`, from `kindling.sandbox`. The profile allows by default and then denies, and a rule given later wins over an earlier one. For the workspace of `T-1` under a data directory `/D`, a repository under the home `/H`, and a path `/H/toolchain` that the deployment names, it is:

```
(version 1)
(allow default)
(deny file-write*)
(allow file-write* (subpath "/D/workspaces/trees/T-1") (subpath "/D/workspaces/scratch/T-1"))
(deny file-write* (subpath "/D/workspaces/trees/T-1/.git"))
(allow file-write-data (literal "/dev/null") (literal "/dev/zero") (literal "/dev/stdout") (literal "/dev/stderr"))
(deny network*)
(deny signal (target others))
(deny file-read* (subpath "/H") (subpath "/D"))
(allow file-read* (subpath "/D/workspaces/trees/T-1") (subpath "/D/workspaces/scratch/T-1") (subpath "/H/repository") (subpath "/H/toolchain"))
(allow file-read-metadata (literal "/D") (literal "/D/workspaces") (literal "/D/workspaces/scratch") (literal "/D/workspaces/trees") (literal "/H"))
```

| Rule | What it denies or allows |
|---|---|
| Writes | Denied everywhere, then allowed in the task's workspace and in its scratch directory, which holds the command's home and temporary directory; denied again in the workspace's `.git`. Not in `/tmp` at large, not in the repository, not in another task's workspace. |
| The network | Denied, both ways. No setting opens it. |
| Signals | Denied to every process outside the command's own sandbox, so a command cannot end another program of the user's, the deployment among them. A command can signal its own children. Claude's review of iteration 7 found the rule missing: a confined `kill` ended a process that the review had started outside. |
| Reads | Allowed by default. Denied for the user's home directory (from the password database, not from `HOME`) and for the deployment's data directory, which holds the keys and every workspace. Allowed again for the task's own workspace and scratch directory, the project's repository (which nothing lets a command write), and each path that the deployment names. The metadata of the denied directories above those, and nothing else of them, so that git can find the repository (032). |
| Environment | `PATH` (`/usr/bin:/bin:/usr/sbin:/sbin`, unless the deployment names another), `HOME` and `TMPDIR` in the scratch directory, `LANG` and `LC_ALL`. Nothing else of the caller's. |
| Input | `/dev/null`. |
| Time | 30 seconds for a command of the worker's (`KINDLING_RUN_LIMIT`, shorter than the `mcp` entry's 60), 120 for a check (the workshop's `limit`). At the limit the command's whole process group is ended. |
| What is left behind | When a command ends by itself, what it left running in its group is ended too. |
| Output | 16,000 bytes, the end of it, with how many were cut. |

The settings of a real deployment: the server's under `env` of the `mcp` entry `shell` in `agent.yml` (`KINDLING_DATA`, and if needed `KINDLING_READABLE`, `KINDLING_PATH`, `KINDLING_RUN_LIMIT`); the checks' in the workshop's entry, `data`, `readable`, `path`, `limit`, and each project's `check` beside its repository (`repositories.example.yml`). Both are needed, and nothing ties them (033).

**It fails closed.** A machine without `sandbox-exec` has no `run` tool, and the workshop is not mounted when a project names a check. No setting, variable or switch runs a command unconfined.

### What the sandbox does not stop

`sandbox-exec` with a profile that allows by default is a guard against accidents and against the obvious reads and writes. It is not a boundary that holds against a determined program. Richard should accept these before a real model is given the tool:

- **Reads outside the home directory are open.** A command can read the system, the installed programs and every file elsewhere on the disk that the user can read.
- **System services are reachable.** The profile does not deny inter-process calls. A command can ask services of the user's session, the keychain's among them, for whatever they give a command-line program without a prompt. No test checks this, because a test must not touch the real keychain.
- **A command can use the machine's processor and memory without a limit,** within its time.
- **`sandbox-exec` is deprecated by Apple.** It works on this version of macOS, and knap used it here.
- **What a command reads can leave through the model.** There is no network in the sandbox, but the command's output goes to the model, and with a remote endpoint that is a way out.
- **knap had Docker underneath its sandbox.** Kindling has none: the profile is the only layer.

Three more that the builder saw while building it:

- **A process that leaves its group outlives the command.** The time limit and the end of a command end its process group; a program that starts a new session (`setsid`) is not in it. The output is read for five seconds more and then let go.
- **The repository is readable as a whole,** so a command can read, with git, what other tasks committed on their branches; not what they have not committed.
- **What a command writes in the workspace is read without the sandbox,** by the server's file tools, the workshop's commit and the reviewer's patch. A link that leads out of the workspace is refused by the file tools and committed as a link; a hard link to a denied file is refused by the sandbox (a test).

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
| The protocols | `protocols/work.charter`, `work.protocol.json` | `Work`, with four roles (since iteration 7 each `SealedN` carries `checkN`, `passed`, `failed` or `none`, and the reviewer's answer to it has it as an input): `lead` and `reviewer` (`User`), `worker` (`Agent`), and `workshop` (`Service`), whose messages are its effects. `Assign` (with `projectId`) to the workshop; `Ready` (with `workspace`) to the worker, or `Unavailable` (with `reason`) to the lead; then up to three passes, each `PatchN` to the workshop, `SealedN` (with `commitN`) to the reviewer, and `TakeN` (with `taken`) to the workshop or `ReturnN` to the worker; after the third, `Take3` or `Drop` to the workshop; then `Merged` (with `merge`), `MergeFailed` (with `reason`) or `Dropped`, to the lead. Only the workshop binds `outcome`, and each ending does. Eighteen messages; shown safe, and shown to complete. |
| | `protocols/plan.charter`, `plan.protocol.json` | `Plan`, between the lead and the planner: `Ask` (the page mints `planId`); then rounds, each a `Propose` with a `taskId` that the planner mints, answered by `Accept` or `Decline`; `Finish` binds `summary`, which `Propose` adorns `nil`, so it ends the proposing. `acceptedBy` and `why` are `@private`, as the branch-only values of `Work` are. |
| The deployment | `tinderbox.yml` | Tinderbox's plugins: log, state, runtime with both protocols, a function at the worker and one at the planner, the knowledge server, the bridge, the trajectories of the agents' turns with their routes, the HTTP surface with `session` and `cors`; and Kindling's: the workshop at `Work/workshop`, the parts |
| The agents | `agent.yml`, `prompts/worker/`, `prompts/planner/`, `model.example.yml` | A patch given by name: the functions stand down, `agent` at `Work/worker` and at `Plan/planner`, each with Kindling's own `instructions` and `work` prompts, and `knowledge-tools` for both roles. The model is in `model.yml`, which git does not keep. |
| The grants | `setup.sh` | Olga is bound to `Work/lead` and `Plan/lead`, and each role is granted what she reads. The leads and the reviewer hold `runtime.log:read` and `trajectory.events:read`, and `Work/lead` `runtime.parked:read`; releasing and the consumers stay the operator's. The worker and the planner read `Project`, `Task`, `Component`, `Document`, `Section`, and nothing else. The bridge also reads `Project` and `Component`, to link a task to them. The workshop has no grant: it reads the project's id from `Assign`. |
| The parts | `src/kindling/parts.py`, `tinderbox.yml` | Kindling's own plugin, `kindling.parts:Parts`: it needs the app and the gate, reads the states of the plugins beside it through `ctx.home`, and hears `PluginChanged`, `PluginRemoved` and `PluginFailed`. `GET /parts`: each part with its id, its class, its state, what a pending part waits for and what a failed part failed with (the error's class and message), and the number of the next change; `GET /parts/events?from=`: each change from a number on, as server-sent events, kept in the process since the plugin was mounted. Both take `kindling.parts:read`, a noun that the plugin tells the gate is Kindling's own, and which `setup.sh` grants to the operator. |
| The supervisor | `tinderbox.yml` | `supervisor`, with `restarts: 3`, `within: 60`, `give_up: leave` |
| The workshop | `src/kindling/workshop.py`, `src/kindling/workspace.py`, `tinderbox.yml` | Kindling's actor of `Work/workshop`, `kindling.workshop:Workshop`, a subclass of `RoleActor`. Its actor, `Bench`, does the git work of a turn in a thread and fills the template: after `Assign` a git worktree of the project's repository on the branch `kindling/<task>`, under `.data/workspaces/trees/`, and `Ready`, or `Unavailable` with why; after `PatchN` a commit, the project's check on it in the sandbox, and `SealedN` with both; after a take the merge of the taken commit into the project's branch, the end of the worktree, and `Merged`, or `MergeFailed` with why; after `Drop` the end of the worktree and `Dropped`. Each turn asked twice does its work once. A project's repository is a setting, `repositories`, by the project's id. Before each ask of `Work/worker` it puts the task's workspace back to its last commit (`git reset --hard`, `git clean -fdx`), listening to `Asking`. `GET /workspaces/{task}/patch?commit=`: the files and the difference from the commit that the workspace began from up to a commit of the task's branch, the branch's last with none, for a role of `Work` whose record has the task; any other role is 403 `NotOfTheTask`, and a commit that is not of the branch 404. `GET /workspaces/{task}/check?commit=`: the check of a sealed commit, its command, result, status and output, for the same roles; 404 when no check was run on it. A project's `check` is a setting beside its repository; with one named, the workshop is not mounted on a machine without `sandbox-exec`. Every git command names its repository and reads no configuration of the machine's; a repository that is the checkout Kindling runs from is refused at mount. |
| The sandbox | `src/kindling/sandbox.py` | `Sandbox`: a command to `sandbox-exec -p <profile> /bin/sh -c <command>` in a `Place` (the workspace, a scratch directory, the repository), one method for each rule (`writes`, `network`, `reads`) and for the environment and the end of the process group; `available`, whether this machine has the mechanism; `run`, which refuses with `NoSandbox` without it, ends the group at the time limit and after the command, and caps the output at its end. |
| The shell | `src/kindling/shell.py`, `agent.yml` | `python -m kindling.shell`, an MCP server written with `fastmcp`, which the `mcp` entry `shell` starts and offers to `Work/worker` with the prefix `shell`: `shell_list_files`, `shell_read_file`, `shell_write_file`, `shell_changes`, and `shell_run`, which runs a command in the sandbox and is there only when the machine has it. None names a task: the server reads the task from each call's `_meta`. A path that leaves the workspace or reaches into `.git` is refused, and the model is told so. The directory of the workspaces is given under `env`, since the server inherits nothing of the deployment's environment. |
| The broken worker | `src/kindling/worker.py` | `kindling.worker:broken` raises `WorkerBroken` on every turn, which the retry policy does not name; what the test of the parts puts at the worker |
| The import | `src/kindling/makeup.py` | `python -m kindling.makeup`: a file of the form of `primitives.yaml` to a project's components, documents and a section for each heading of a document, written through the HTTP surface as one batch of what differs. The file is read as YAML as it is; a summary that is not a text is refused. |
| The worker as a function | `src/kindling/worker.py` | What the tests run at `Work/worker`: it answers each pass at once |
| The planner as a function | `src/kindling/planner.py` | What the tests run at `Plan/planner`: a task for each component that the goal names by its id, one a turn, with the `taskId` `<planId>.<n>`, and then `Finish` |
| The facts | `tinderbox.yml`, `bridge` | From `Plan`'s `Accept`: the task, with `title` and `brief`, linked `of_project` to its project and `about` to its component. From `Work`: what each message says of its task, `assigned_by`, `patchN`, `fixN`, `outcome` |
| Planning | `Plan`, and the page | A task is made from the lead's `Accept`; the page writes no task. Projects stay the operator's import (the lead can still add one by hand), and `depends_on` links stay the lead's own, on a task's page. |
| The page | `ui/` | The workshop's messages on a task's page, each in words: the workspace ready on its branch or unavailable and why, each sealed patch with its commit, the take with its commit, merged with the merge's commit or not merged and why, dropped; a task's state "with the workshop" between them. The lead's assignment carries the board's project; the reviewer's take names the sealed commit, copied from her turn. The patch of a task on its page, for the lead and the reviewer of `Work` (`kindling-patch`), up to the last sealed commit: the files, the difference with its added and removed lines, and "Read again". Sign in, to a role, and out; a project's board, each task with its component; a project's plans: ask for one, each proposal as it arrives with its component by name, accept or decline, whether the planner finished, and what it did; what the project is made of; a task's page with every message and parked turn of it, from the stream of the log alone, and what the worker's agent did; the operator's parked turns with why, and the consumers; the operator's parts with their states and each change as it comes (`kindling-parts`); a note when the runtime is not there, and when the stream of the log stopped, with "Follow again". An agent's turn is `kindling-trajectory`: its runs from `GET /trajectories`, then the stream of that turn from its last event. Elements with Lit's decorators: `kindling-app`, `kindling-plans`, `kindling-trajectory`, `kindling-parts`, `kindling-patch`. No timer. |
| Tests | `tests/` | The sandbox, rule by rule, against targets that each test makes (`tests/test_sandbox.py`): the workspace read and written; a write outside, in the repository, in another task's workspace, in `.git` and under `/tmp` refused; a denied home, data directory and other workspace, and the workspace and repository allowed again inside them, and a named path; git's status, diff and log with the repository read only, and its commit refused; a hard link to a denied file refused; a connection to the test's own listener refused; the environment; a command at its limit ended with what it put in the background, one that left a process in the background, and no input; the cap; no mechanism, no command; the profile, exactly. The tool and the check (`tests/test_commands.py`): the agent runs commands and sees their output, a command at its limit, each call in the trajectory; a sealed patch with `passed`, `failed`, `failed` at the limit and `none`, the output read by the reviewer and the lead and refused to others; the server with no `run` without the mechanism; the workshop refused with a check and no mechanism. Each deployment of the tests has a git repository that the test makes, for the projects `small`, `P-1` and `p`. The workshop (`tests/test_workshop.py`, with `scripted.ShellWorker`): the worker asked once, after `Ready`, with `workspace` in its record; a file written through the server is in its task's workspace and nowhere else, a path outside is refused and the model sees it, a write while the model decides does not run, each call is in the trajectory; the reviewer's turn has the commit's id and the route the patch up to it, and the lead of `Plan` and the operator are refused; no consumer of Kindling's; a project with no repository and a task id that names no branch, each `Unavailable` with why and `not_done`; a patch sent back is worked on in the same workspace, each pass a commit in the reviewer's record and the route up to each, and the take `Merged` into `main` with the merge's commit; two tasks write a file of one name, each in its own workspace, the first take merged and the second `MergeFailed` on the conflict with `main` unmoved; an ask that wrote a file and failed, and the next ask that finds the workspace at its last commit; the workshop's actor asked twice for each of its turns on a host of the test's own, doing its work once. A path of `Work` that ends without `outcome` is refuted by the verifier. The parts, read by the operator and refused to the lead; a broken worker that fails the runtime, three restarts and the part given up, the board still read and the task waiting, then the corrected file and `SIGHUP`, the runtime active and the task done, in one process; The four questions of `Plan` on the host; both charters and their documents; a plan over HTTP with the function at the planner, one proposal accepted, assigned and taken, one declined; an accepted proposal about a component that is not there; the planner's agent reading the components, proposing two tasks and finishing, and the trajectories of a planner's and a worker's turn read by both leads and the reviewer; the story with the function at the worker; the lead's and the reviewer's streams; the import twice; the worker's agent; a parked turn; the plan of the agents' deployment; iteration 1's second tab, blocked task and page of another origin. The agents are `tests/scripted.py`, Pydantic AI's `FunctionModel` behind subclasses of `AgentRole`. |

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
| Does a protocol depend on it: a role needs what it did before the role acts, a workspace or a commit? | A service role of the protocol, with an actor plugin that does the work in its turn and says what came of it, a failure too, in a message. A consumer of the log cannot be in time for it (iteration 6). |
| Does it keep something durable in step with the log, which no role waits for? | A consumer plugin, so an operator sees its place and can retry and rewind it. |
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
                        the workshop, the actor of Work/workshop, and the MCP server of the workspaces' files;
                        the sandbox of a command
  ui/                   the page
  tests/                the tests, a small project's makeup, and the model of the tests
  docs/
    iteration-1.md      what the first iteration is
    iteration-2.md      what the second iteration is
    iteration-3.md      what the third iteration is
    iteration-4.md      what the fourth iteration is
    iteration-5.md      what the fifth iteration is
    iteration-6.md      what the sixth iteration is
    iteration-7.md      what the seventh iteration is
    friction/           one note for each finding
  BRIEF.md              the standing rules for whoever builds it
```

## Direction, not yet planned

- A forge for pull requests; an agent at the reviewer. A setting that opens the network to a project's check; bubblewrap for Linux.
- A taken patch that is loaded into the running factory (firebox's `hmr`).
- A decision model that classifies a task before anyone starts it.
- A planner that proposes which task depends on which, and a plan that is revised.
- Kindling as one of its own projects.
