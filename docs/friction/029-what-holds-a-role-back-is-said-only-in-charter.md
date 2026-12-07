# 029 What holds a role back until an earlier message is in its record is said only in flint-lang's specification

class:      docs
doing:      the first question of iteration 6: does the engine hold the worker back until the workshop's `Ready` is in its record, with no other mechanism?
expected:   `docs/host.md`, "Dispatch by the log", and `docs/actors.md`, "The turn".
got:        the documents say when a role is asked, and not what keeps it from being asked. `docs/host.md` says that a role is asked when it "has a message enabled" (the picture, DISP-1, DISP-2) and HOST-4 that `turns` gives a turn for each enactment that the role "has a record of and can send in". Neither says when a message is enabled. That is flint-lang's specification, 9.6, TPL-3, statement 3: there is a template of a message only when "the role has seen a value" of each of its inputs that is not a key. So `Patch1 { in workspace; ... }` has no template until the worker has received `Ready`, which alone binds `workspace`, and the worker is not asked. The answer is yes, and it was read in flint-lang.
workaround: none needed: the charter makes `workspace` an input of each patch. Every test of iteration 6 that runs the worker holds it (`tests/test_workshop.py`); the first checks that the worker's first ask had `workspace` in its record and that it was asked once.
easier if:  `docs/host.md` said in one sentence that a message is enabled when the role's record has a value of each of its inputs (TPL-3), so that an input is how a protocol orders two roles.
