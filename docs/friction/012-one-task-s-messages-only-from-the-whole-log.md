# 012 The messages of one task are had only by reading the whole log from its start

class:      awkward
doing:      a task's page that "shows every message from the stream" (iteration 2, "What is in"), for the lead and the reviewer, who now hold `runtime.log:read`
expected:   a way to read what happened in one enactment as a watcher who may see every entry: the enactment's entries by its keys, or the stream from a start for those keys. `docs/runtime.md` has `GET /record?keys=`, which is the caller's role's record ("The role's record of one enactment"), and for the lead that is `Assign` and the ending, as before.
got:        the stream is the one way, and it has no filter ("No filter by kind or protocol. The reader filters"). A page that is loaded again has no last `id` ("a reader that must miss nothing stores its offset itself"). So to show one task's patches and returns after a reload, the page reads the log from `earliest`, every entry of every task, and keeps those of each task. With the lead's grant this works, and the test `test_story.py::test_the_lead_and_the_reviewer_follow_every_message` holds that every message of a task comes.
workaround: `ui/src/live.ts` opens `GET /events?from=earliest` at each load, and `ui/src/story.ts` keeps the entries of each task, marked `// friction 012`. The cost grows with the log, not with the task.
easier if:  `GET /events?keys={"taskId": ...}` (or the same on `GET /record` for a role with `runtime.log:read`), so that a page reads the one enactment that it shows.
