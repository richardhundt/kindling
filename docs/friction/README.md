# Friction

One note for each thing that was awkward, missing, wrong or surprising while building Kindling on Tinderbox. A note is a finding, not a design: it says what happened, and whoever reads it decides what Tinderbox does about it.

## The form

A file `NNN-a-few-words.md`, numbered in the order found:

```markdown
# 003 A consumer cannot add a route of its own

class:      blocker | awkward | docs | surprise
doing:      what I was building, in a sentence
expected:   what I thought would work, and where I read it (a document and its section, or "nowhere")
got:        what happened: the error as it was printed, or what was missing
workaround: what I did instead, with the file and line; or "none: stopped here"
easier if:  one sentence on what would have made it easy. Not a design.
```

## The four classes

| Class | When | What the builder does |
|---|---|---|
| `blocker` | The only way on is to change Tinderbox, to import something that Tinderbox does not export, to copy Tinderbox's code, or to take a workaround that the rest of the app would be built around | Writes the note, **stops**, and reports |
| `awkward` | It works, with more code or a detour that stays in one place | Takes the detour, marks it in the code with the note's number, goes on |
| `docs` | The documents did not answer, or said something that is not so, and the source or an example had to be read | Writes down which question and where the answer was, goes on |
| `surprise` | It worked, and not as expected: a name, a default, an error's words, an order | Writes it down, goes on |

Three notes of the class `awkward` about one part of Tinderbox are a `blocker` together: stop and report.

## What a note is not

- Not a bug of Kindling's own. Those are fixed.
- Not a wish for a feature that nothing in the iteration needed.
- Not a place for a workaround's code: that is in the source, marked `# friction 003`.

## The notes

| Note | Class | Title | What came of it (Claude, after checking) |
|---|---|---|---|
| [001](001-no-way-from-a-charter-to-a-document.md) | docs | No document says how a charter becomes a protocol document | Answered in Tinderbox, 2026-12-03: `python -m tinderbox.runtime compile work.charter` (`docs/runtime.md`, RUNTIME-11). It writes this project's document to the byte; `protocols/compile.py` is still here. |
| [002](002-the-form-of-a-filled-template-is-not-written.md) | docs | The JSON form of a filled template is written nowhere | Answered in Tinderbox, 2026-12-03: an example beside `POST /messages` in `docs/runtime.md`. |
| [003](003-a-person-follows-only-the-messages-of-its-role.md) | awkward | A person's page can follow only the messages of its own role | The detour is gone in iteration 2: the lead and the reviewer hold `runtime.log:read` (Tinderbox, 2026-12-04, operating by scopes) and get every entry. What is left of it is 012. |
| [004](004-readiness-is-held-by-the-page-alone.md) | awkward | "A task is ready" has no place but the page | By design: only the record decides what a role may send. The rule is Kindling's, for a role that reads the graph and assigns. |
| [005](005-a-person-signs-in-with-a-made-key.md) | surprise | A person made by the operator's commands signs in with 32 random bytes | Open: a small choice of Richard's. |
| [006](006-a-quoted-value-in-a-list-finds-nothing.md) | surprise | A quoted value in a list's condition finds nothing | Answered in Tinderbox, 2026-12-03: a quoted value is read in a list and in a group (`docs/knowledge.md`, FIND-9). Outside both, quotes are part of the value, as in PostgREST. The page still lists its ids bare. |
| [007](007-a-patch-cannot-change-the-kind-of-an-entry.md) | surprise | A patch that gives an entry another plugin keeps the settings of the one before | Answered in Tinderbox, 2026-12-04, as it is: `firebox/docs/kernel.md`, "Patches", says that the settings stay under a patch that gives another name, with what a deployment does instead, and CONFIG-2 holds it. Whether a new `name` should start from empty settings is still Richard's. |
| [008](008-primitives-yaml-is-not-yaml.md) | awkward | Tinderbox's `primitives.yaml` is not read by a YAML parser | Answered in Tinderbox, 2026-12-04: each `summary` is a folded text, and `tests/test_primitives.py` loads the file. The detour in `makeup.py` is gone since 2026-12-04: the file is read as YAML as it is, and a summary that YAML does not read as a text is refused with a sentence. |
| [009](009-an-id-with-a-slash-has-no-route.md) | surprise | An entity whose id has a slash cannot be read by its route | Answered in Tinderbox, 2026-12-04, on Richard's word: the id of one entity is the rest of the path (`docs/server.md`, REST-13), so `GET /entities/Section/tinderbox%3Adocs%2Fserver.md%3A3` finds it. The page and the tests still read many entities by a list, which is one request for a hundred and was never the detour; what they said of the route is corrected, and the story test reads one document by its route. |
| [010](010-the-model-s-endpoint-is-only-a-setting.md) | awkward | Only the key of a model comes from the environment; its endpoint and name must be in a file | Answered in Tinderbox, 2026-12-04, in words: `docs/runtime.md`, "The model of an entry", says that only the key comes from the environment and that a machine's endpoint goes in a patch given by name. No `url_env`. |
| [011](011-the-decision-of-one-message-has-another-form.md) | docs | The decision of a role that can send one message is not in the form that the document gives | Answered in Tinderbox, 2026-12-04: `docs/fillers.md` says what the answer is when the role can send one message. That a filler's own error ends `run` is by design. |
| [012](012-one-task-s-messages-only-from-the-whole-log.md) | awkward | The messages of one task are had only by reading the whole log from its start | Confirmed. Open: Richard's to decide, with 003: what a page reads of one enactment. |
| [013](013-runtime-md-says-a-session-is-not-built.md) | docs | `docs/runtime.md` says that a browser cannot open the stream and that a session is not built | Answered in Tinderbox, 2026-12-04: the two limits in `docs/runtime.md` say what is so, and point at `docs/server.md`. |
| [014](014-the-arguments-of-the-knowledge-tools-are-in-the-source.md) | docs | The arguments of the knowledge tools are written only in the source | Answered in Tinderbox, 2026-12-04: each tool's arguments, the direction of `incoming`, and what comes back, in `docs/tools.md`. |
| [015](015-the-form-of-a-change-in-a-batch.md) | docs | The form of a change in `POST /batch` is not in a document | Answered in Tinderbox, 2026-12-04: an example of a batch and the members of each change, in `docs/server.md`. |
| [016](016-the-lead-of-two-protocols-signs-in-twice.md) | awkward | The lead of two protocols is two roles, and a session is for one | Confirmed: it is what `docs/server.md` says of a session. Open: Richard's to decide whether a session may be for several roles of one person. |
| [017](017-plan-compiles-and-does-not-complete.md) | surprise | `Plan` is compiled, and its verdict says that it does not complete | Confirmed, and two things. The command does not say the verdict: open, a small change in Tinderbox. And the charter that Claude drafted lets a plan finish with no proposal, which by flint-lang's DON-1 is never done: open, Richard's to decide whether `Plan` is reshaped. |
| [018](018-an-open-stream-holds-a-stop-for-the-grace.md) | surprise | An open stream holds the stop of a deployment for the whole grace | Confirmed by Claude, 2026-12-04: interrupted with `GET /events` open at a grace of 3, the stream ended after 3.1 s and the process after 3.8 s. EVENT-7 holds when the kernel stops the web server, which is what its test does; from a shell uvicorn takes the interrupt itself, so the app is not told first (read from the source, not yet shown by a test). Open: a fault in Tinderbox against its own rule. |
| [019](019-a-broken-filler-fails-the-runtime.md) | surprise | A broken filler fails the part `runtime`, and seven other parts go down with it | Answered in Tinderbox, 2026-12-05: the runtime takes a filler at any time, and a filler's fault is its own plugin's (`docs/runtime.md`, RUNTIME-6 and ROLE-13). The part `worker` fails and is restarted alone. `tests/test_parts.py` and the README say what is so now. |
| [020](020-a-corrected-worker-does-not-bring-back-the-failed-runtime.md) | awkward | Correcting the worker's entry does not bring back the runtime that was given up | For a broken worker, answered with 019: the worker's entry is what the operator corrects, and the detour is gone from the test. What is left is by design: a part that failed and whose entry did not change is not tried again by a reload. That is Cordis's rule (the paper, section 4.4: a retry is a revision), and firebox keeps it. |
| [021](021-what-a-part-is-is-read-from-the-source.md) | docs | What a part is, and the members of its state, are read from firebox's source | Answered in firebox's reference, 2026-12-05, in its working tree and not yet published: `Group.plugins` and the three fields of `Standing` are named. |
| [022](022-the-stream-of-the-log-goes-with-the-runtime.md) | awkward | The stream of the log goes down with the runtime, and a page's stream does not come back by itself | Open. Since 2026-12-05 the stream outlives a filler's failure, because the runtime is not unmounted for it. It still ends when the part `runtime` itself is replaced, and a browser still gives up at the 404. |
| [023](023-how-a-server-reads-meta-is-in-a-test.md) | docs | How an MCP server reads the turn from `_meta` is written only in a test's server | Answered in Tinderbox's `docs/mcp.md`, 2026-12-05: a section "What a server reads" with the three lines of a tool, and what each key holds. |
| [024](024-the-worker-is-asked-before-its-workspace-is-made.md) | awkward | The worker's agent can be asked before the plugin that follows the log has made its workspace | Claude proposed that a role's asks wait for a consumer, and Richard rejected it on 2026-12-05: a protocol must not stall on a consumer. Record 0001 stands as it is. Closed by iteration 6 (the builder, 2026-12-05), with no change in Tinderbox: the workshop, a role of `Work`, makes the workspace in its own turn and sends `Ready` with the branch's name, and each patch of the worker has `workspace` as an input, so the engine holds the worker until `Ready` is in its record (029). The hold on the worker's ask, and the plugin that followed the log, are gone. |
| [025](025-the-status-of-a-plugin-s-error-is-in-the-source.md) | docs | Which status the error of a plugin's route gets is written in the source | Answered in Tinderbox's `docs/server.md`, 2026-12-05: an error of a plugin's own gets its status by its base class. |
| [026](026-a-consumer-of-one-s-own-writes-what-the-bridge-has.md) | awkward | A consumer of the deployment's own writes its place, its set-aside entries and its retry from nothing | Claude proposed the loop of a consumer as a class of the runtime, and withdrew it on 2026-12-05, since the second consumer is gone. Closed for Kindling by iteration 6 (the builder, 2026-12-05): no plugin of Kindling's follows the log any more, and `TaskWorkspaces` with its place, set-aside list, retry and rewind is deleted. What the note says of Tinderbox still holds for the next consumer of a deployment's own. |
| [027](027-a-turn-asked-again-finds-what-the-failed-ask-wrote.md) | surprise | A turn that is asked again finds what the failed ask wrote, and the server cannot tell the two asks apart | Open. Tinderbox's `docs/mcp.md` now says so. A turn does not carry its attempt, so the `mcp` plugin cannot send it without a change in the host. |
| [028](028-a-hand-run-did-not-end-on-an-interrupt.md) | surprise | A hand run with the page open did not end on an interrupt, and the cause was not found | Open, not reproduced. Claude ran two more probes on 2026-12-05 with the default grace and two streams that reconnect as a browser does, one of them after a task was patched and taken: each ended with status 0 after 11 seconds. With the builder's four that is six runs without the hang. |
| [029](029-what-holds-a-role-back-is-said-only-in-flint-lang.md) | docs | What holds a role back until an earlier message is in its record is said only in flint-lang's specification | Answered in Tinderbox's `docs/host.md`, 2026-12-05, "Dispatch by the log": a message is enabled when the role's record has each of its inputs, and what a role needs when it acts comes with a message. |
| [030](030-a-role-type-is-only-a-name.md) | docs | A role type is only a name to Tinderbox, and only flint-lang says so | Answered in Tinderbox's `docs/runtime.md`, 2026-12-05: a role type is a name for a reader of the charter, and a service role fails in band. |
| [031](031-a-kind-of-actor-that-also-adds-routes-is-read-from-the-source.md) | docs | That a kind of actor may need more and add routes is read from `RoleActor`'s source | Answered in Tinderbox's `docs/runtime.md`, 2026-12-05: the types of `actor`, and that a subclass may need more and extend `mount`. |
| [032](032-git-needs-the-directories-above-a-denied-repository.md) | surprise | git in the sandbox needs the metadata of each denied directory above the repository | Open: the sandbox's, not Tinderbox's. The profile allows that metadata by `literal`, and nothing else of those directories. |
| [033](033-the-sandbox-s-settings-are-given-twice.md) | awkward | The sandbox's settings are given twice: to the workshop's entry, and as variables to the MCP server | Open, and it needs no change in Tinderbox. Claude's reading, 2026-12-05: Kindling can start its server from a subclass of Tinderbox's `mcp` plugin, whose `toolset` step is the documented place to make the server's settings, and take them from the workshop's entry. Then they are named once. It matters for safety: today a deployment can deny one data directory to the checks and another to the worker's commands. |
