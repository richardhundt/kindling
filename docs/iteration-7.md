# Iteration 7: the worker runs commands in a sandbox, and the workshop checks each sealed patch

**Status, 2026-12-05:** scoped by Claude on Richard's word ("Okay, let's do the next iteration"). Nothing is built. The build starts on his word, because this iteration gives a model a tool that runs commands on the machine. What is in and what is out are Claude's reading and his to change. The choices that are his, and the risk that remains, are in the last two sections.

Until now the worker changes files and cannot build or test them. This iteration gives it a tool that runs a command in its task's workspace, confined by a sandbox. It also has the workshop run the project's check on each sealed patch, so the reviewer learns whether the tests pass from a deterministic role and not from what the model says.

## What Richard said that this iteration follows

- On tools that act outside the knowledge base, 2026-12-05: "The escape hatch with MCPs gives you a way to give agents tools which do other things outside of the knowledge base. In `knap` these ran shells in docker containers which were additionally sandboxed with bubblewrap and git worktrees."
- On deterministic roles: "We designed this from the start to have oracles and other deterministic roles participate. They just need to be written - along with the protocol - to either never fail, or when they do to communicate failure via a protocol message, so everything stays in band."

## The story

1. The worker's agent has a new tool, `run`. It runs a shell command in the workspace of its task and gets back the exit status and the output.
2. The command can read and write the workspace. It cannot write anywhere else, cannot use the network, and cannot read the home directory, the deployment's keys or another task's workspace.
3. The worker reports a patch. The workshop commits it, runs the project's check on that commit in the same sandbox, and passes the patch on to the reviewer with the commit's id and the check's result: passed, failed, or none when the project names no check.
4. Rita sees the result beside the patch, and can read the check's output.

## The sandbox

The mechanism is macOS's `sandbox-exec`, as in knap on this machine. A command runs as `sandbox-exec -p <profile> /bin/sh -c <command>`. The profile allows by default and then denies, and a later rule wins over an earlier one:

| Rule | What it denies or allows |
|---|---|
| Writes | Denied everywhere, then allowed in the task's workspace and in a temporary directory that belongs to the task. Not in `/tmp` at large, and not in git's own files. |
| The network | Denied, with no setting that opens it in this iteration. |
| Signals | Denied to every process outside the command's own sandbox. This rule was not in the scope as Richard read it: see "Found in review". |
| Reads | Allowed by default, as knap found necessary for a toolchain to run. Then denied for the user's home directory and for the deployment's data directory, which holds the keys and every other task's workspace. Then allowed again for the task's own workspace, for the project's repository (read only, so that git can read), and for each path that the deployment names. |

| Other limit | What |
|---|---|
| Environment | A command gets `PATH`, a home and a temporary directory of its own, and the locale. It gets nothing else from the server's environment. |
| Time | A limit for each command, shorter than the `mcp` entry's own. At the limit the command's whole process group is ended. |
| Output | A cap on what goes back to the model. |
| Input | None. A command that waits for input ends at the time limit. |
| What is left behind | Every process that a command started has ended when the tool returns. |

**It fails closed.** A machine without `sandbox-exec` has no `run` tool, and the workshop's plugin fails at its mount when a project names a check. No setting runs a command unconfined.

**Only `sandbox-exec` is built.** Linux's bubblewrap would be a second kind behind the same class. It cannot be tested on this machine, so it is not written.

## What is in

| Part | What |
|---|---|
| `kindling.sandbox` | One class that turns a command into a confined one, with one method for each rule above, and a check that the mechanism is there. |
| The tool `run` | In Kindling's MCP server. It takes a command and gives the exit status and the output. A refusal and a time limit are results that the model sees. |
| A project's check | A setting beside the project's repository: a command, such as `python3 -m pytest -q`. It is the deployment's to name, never the model's. |
| The workshop runs the check | When it seals a patch: after the commit, in the same sandbox, with a time limit. It keeps the output beside the workspace. |
| The result is in band | The sealed patch carries the result: `passed`, `failed` or `none`. A check that ends at its time limit is `failed`, and its output says so. |
| The reviewer's page | The result beside the patch, and the output through a route for the roles that may read the patch. |
| The worker's prompt | Says that it can run commands, and that it has no network. |

## Questions to answer before the page is touched

| Question | How | If the answer is no |
|---|---|---|
| Does each rule of the profile hold on this machine? | A test for each rule, as "What the tests may probe" allows | A `blocker` for that rule: say which |
| Does a rule that is given later win over an earlier one, so that the workspace is readable inside the denied data directory? | A test | A `blocker` |
| Does git's read of the task's worktree work in the sandbox, with the repository read-only? | A test: `git status` and `git diff` | A note, and what the profile needs |
| Are the processes of a command gone when the tool returns, also one that the command put in the background? | A test | A `blocker` |
| Is a call of `run` kept in the turn's trajectory, with the command and its output? | A test | A note |

## What the tests may probe, and what they must not

A test that checks a denial tries the thing that is denied. If the profile were wrong, the attempt would succeed. So every target of such a test is one that the test made:

- **A write outside the workspace:** to a path in the test's own temporary directory.
- **A read that is denied:** of a file that the test wrote for the purpose, inside a directory that the profile denies. The probe reports only whether the file could be read, and never its content.
- **The network:** a connection to a listener that the test itself opened on `127.0.0.1`.
- **Never** a real file of the user's: nothing in the real home directory, no real key, no keychain, no SSH directory, no other checkout.

## What the builder must not do

- Run no command through the sandbox, in a test or by hand, that a test did not write. Call no model endpoint.
- Use no `sudo`, change no setting of the system, install nothing. `sandbox-exec` confines child processes and changes nothing on the machine.
- Do not touch Docker.
- Write no way to run a command unconfined, also not behind a setting "for tests".
- The git limits of iterations 5 and 6 hold unchanged, and so does everything in `BRIEF.md`.

## What is out

- Bubblewrap, Docker, and any second layer of confinement.
- A setting that opens the network. A project whose check must download something cannot be checked yet.
- A check that the model names or changes.
- A run against a model. That is Claude's to do by hand, on Richard's word.

## Done means

- [ ] The five questions are answered, each by a test that is named.
- [ ] The tool `run` exists in the server, and an agent with a model of the tests runs a command in its workspace and sees the output.
- [ ] A test for each rule: a write outside is refused, the network is refused, a denied read is refused, the workspace is readable and writable, another task's workspace is not readable.
- [ ] A test: a command at its time limit is ended, with everything that it started, and the model is told.
- [ ] A test: on a machine where the mechanism is reported as missing, the server has no `run` tool. The test does this by a subclass of the sandbox's class, not by a setting.
- [ ] A test: a sealed patch carries `passed` for a check that passes, `failed` for one that fails, and `none` for a project without a check. The reviewer reads the output.
- [ ] `Work` still compiles, and the verifier still proves that it completes.
- [ ] The page shows the check's result. It builds, and its type check finds nothing.
- [ ] Kindling's tests pass and pyright finds nothing in `apps/kindling`.
- [ ] Each finding has its note in `docs/friction/`, numbered from 032.
- [ ] `README.md` says what is built, what the sandbox denies, and what risk remains, in the words of the next section.

## The risk that remains

`sandbox-exec` with a profile that allows by default is a guard against accidents and against the obvious reads and writes. It is not a boundary that holds against a determined program. Richard should accept these before a real model is given the tool:

- **Reads outside the home directory are open.** A command can read the system, the installed programs and every file elsewhere on the disk that the user can read.
- **System services are reachable.** The profile does not deny inter-process calls. A command can ask services of the user's session, the keychain's among them, for whatever they give a command-line program without a prompt. No test checks this, because a test must not touch the real keychain.
- **A command can use the machine's processor and memory without a limit,** within its time.
- **`sandbox-exec` is deprecated by Apple.** It works on this version of macOS, and knap used it here.
- **What a command reads can leave through the model.** There is no network in the sandbox, but the command's output goes to the model, and with a remote endpoint that is a way out.
- **knap had Docker underneath its sandbox.** Kindling has none: the profile is the only layer.

## Found in review

Built by the builder with no blocker, 2026-12-05, with notes 032 and 033. Claude's review then probed two things that a profile which allows by default might still permit, each against a process that the probe itself had started:

| Probe | Result | What was done |
|---|---|---|
| A confined `kill` of a process outside the sandbox | It worked: the process was ended. So a command could end any process of the user's. | The profile got the rule `(deny signal (target others))`, and a test of its own. With it the `kill` is refused and the process runs on, and a command still ends its own children. |
| A read of another process's environment | Not possible on this macOS, with or without the sandbox | Nothing |

## The choices in this scope that are Richard's

| Choice of Claude's | The other way | What it costs |
|---|---|---|
| **The workshop runs the project's check and says the result in band.** | Only the tool `run`: the worker tests, and the reviewer has the model's word. | One more value on each sealed patch and a setting for each project. In return the result comes from a deterministic role. |
| The network is denied, with no setting to open it. | A setting of the deployment, as in knap. | A project that downloads during its check cannot be checked. |
| Only `sandbox-exec`. | Bubblewrap as well, written and not tested here. | Kindling's shell works on macOS only. |
| The home directory is denied for reads as a whole, and paths are named back. | An allow-list of what may be read. | knap found that an allow-list fails at the first unlisted file that a toolchain maps. The denied home covers the credentials and the other checkouts. |
| No way to run unconfined. | A setting, as knap had. | A machine without the mechanism has no shell. |
