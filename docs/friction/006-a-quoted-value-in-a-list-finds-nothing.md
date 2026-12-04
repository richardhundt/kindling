# 006 A quoted value in a list's condition finds nothing

class:      surprise
doing:      reading the tasks of a project by their ids: `GET /entities/Task?task_id=in.(...)`, ids from the links `of_project`
expected:   PostgREST's syntax, as `docs/knowledge.md`, "Lists, in PostgREST's syntax", says, where a value may be in double quotes, `in.("a,b","c")`, so that a value can hold a comma or a parenthesis. I quoted each id so that any id would do.
got:        `task_id=in.("T-a","T-b")` is 200 with `[]`, and `title=eq."Task T-a"` too: the quotes are taken as part of the value, with no error. `in.(T-a,T-b)` finds both.
workaround: the page lists the ids bare (`ui/src/board.ts`, `Board.read`); Kindling makes its ids, and none has a comma.
easier if:  quotes read as PostgREST reads them, or a sentence in `docs/knowledge.md` that they are not, and how to list a value with a comma.
