# 004 "A task is ready" has no place but the page

class:      awkward
doing:      letting the lead assign only a task that is ready: open, with no open task that it depends on (iteration 1, story step 3)
expected:   a row of the README's table for it. It is a rule over the knowledge base (the links `depends_on` and the `outcome` of other tasks) that holds back the message that begins an enactment. It does not decide a turn (the lead is a person), it keeps nothing in step with the log, and it gives an agent nothing to call. Tinderbox has no step before a message is accepted (`firebox/docs/kernel.md`, "Known limits": "The host has no step before a message is sent or received"), and `PRINCIPLES.md` keeps it that way on purpose.
got:        nowhere to put it but the page. Anyone with a token for `Work/lead` can send `Assign` for a task that is blocked, or for a task id that the knowledge base has not got at all, and the engine accepts it.
workaround: `ui/src/board.ts`, `ready()`, marked `// friction 004`, decides which tasks the board offers to assign. The test `test_story.py::test_the_engine_takes_a_blocked_task` holds that the server does not.
easier if:  a word in the documents on where such a rule of an application belongs: a filler that a person's form passes through, a protocol that carries the dependency, or the page.
