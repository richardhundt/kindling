# 030 A role type is only a name to Tinderbox, and only flint-lang says so

class:      docs
doing:      the fifth question of iteration 6: is the role type `Service` anything more than a name to Tinderbox? Is a service role asked, parked or shown differently?
expected:   `docs/host.md`, `docs/gate.md`, `docs/runtime.md`, and the returns desk's charter, which has two roles of the type `Service`.
got:        no document of Tinderbox's names a role type: `grep` finds `roleType` and `Service` as a role type in none of `docs/*.md`, and in nothing under `src/tinderbox`. flint-lang's specification, 5.2, says it in a note: "the engine and the verifier do not read role types. A caller can read them to decide which kind of agent takes a role." So a `Service` role is asked, retried, parked, released and shown as any other role; what makes the workshop a service is what its actor does, and that the charter gives each of its failures a message. A role type's entries (`roleType Service { deterministic: true; }`) go to the head of the document (15.5), and nothing reads them either.
workaround: none needed. `Work` declares `roleType Service` for the workshop, as the returns desk does for the carrier, and the deployment names Kindling's actor for it.
easier if:  `docs/runtime.md` said that a role type is a name for the reader of the charter, and that the runtime treats every role alike.
