# 001 No document says how a charter becomes a protocol document

class:      docs
doing:      writing Kindling's one protocol as a charter, to load it in `tinderbox.yml` under `runtime.protocols`
expected:   a command, or a section in `docs/runtime.md` or `docs/server.md`, that turns a `.charter` into the `.protocol.json` with a verdict that `runtime` and `tinderbox.service load` take. Both documents name the document and its verdict ("refused unless a verdict in it shows the protocol safe") and none says where one comes from. The README says only "the charter and the document are flint-lang's".
got:        nothing in `README.md` or `docs/`. `python -m flint`, `python -m flint.ail` and `python -m flint.verifier` have no `__main__`. The only way in the checkout is code in `examples/triage/triage.py`, function `protocol()`: `Charters().documents(text)[name]`, `flint.verifier.verdict.verdict(document.protocol, max_states=3000)`, `document.with_verdict(verdict).to_json()`. `examples/returns-desk/refund.protocol.json` is checked in with no word on how it was made.
workaround: `apps/kindling/protocols/compile.py`, a script of Kindling's own that does what `triage.py` does and writes the JSON beside the charter. It imports the flint-lang names that `triage.py` imports, and types the verdict `Any` as `triage.py` does: `verdict()` gives a `dict` where `with_verdict` asks for a `Verdict`.
easier if:  a command, `python -m tinderbox.runtime document refund.charter`, or one line in `docs/runtime.md` naming flint-lang's command for it.
