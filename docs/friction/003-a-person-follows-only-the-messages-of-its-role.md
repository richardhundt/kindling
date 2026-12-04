# 003 A person's page can follow only the messages of its own role

class:      awkward
doing:      the lead's board, which is to follow a task "as it happens, with no reload" (iteration 1, story step 7) through every pass of patch and review
expected:   `GET /events` with the session cookie as the stream of what happens to the tasks of the board. `docs/runtime.md`, "The log as a stream", says what it is: "A token for a role of a protocol gets the entries of the messages that the role sent or received". So I knew before I tried; I expected some way for a role to follow the enactments that it takes part in, or the facts that the bridge writes.
got:        as `olga` (`Work/lead`) the stream has `Assign` and the endings (`Take1`..`Take3`, `Drop`), which the protocol sends to the lead, and nothing of `Patch1`, `Return1` and the rest. Tried with a stream from `earliest` after one pass: olga 1 event, rita 1, the operator 4. The facts of those messages do reach the knowledge base, which the lead may read, but nothing tells a page that the knowledge base changed. An operator sees each entry, but a session is for one role (`docs/server.md`, "Known limits"), so the lead cannot be an operator as well.
workaround: the page reads the board again on each event of its own stream, and also every few seconds while a task of the board is in flight: `ui/src/live.ts`, marked `// friction 003`.
easier if:  a stream that a role can open of the enactments that it takes part in, or of the facts that the bridge wrote to what it may read.
