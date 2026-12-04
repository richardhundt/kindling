# 017 `Plan` is compiled, and its verdict says that it does not complete

class:      surprise
doing:      compiling the draft of `Plan` from the iteration with `python -m tinderbox.runtime compile`.
expected:   that a protocol that the command accepts and writes is one that completes, as `Work` is (`docs/runtime.md`, RUNTIME-11, speaks only of "shown safe").
got:        the command printed `wrote ...plan.protocol.json` and nothing else. The verdict in the document says `"completes": {"verdict": "refuted"}`, with the run `Ask`, `Finish`: a plan that is finished with no proposal has no value of `taskId`, so no binding of it is whole and it is never done (flint-lang's specification, 9.7, DON-1). In the draft `acceptedBy` and `why` were also required, so a round that was accepted lacked `why` and one that was declined lacked `acceptedBy`; they are `@private` now, as `fix1` and the others are in `Work`, and the counterexample is the same.
workaround: none needed for the story: the runtime loads a protocol that is shown safe, and a plan that ends with proposals is what Kindling runs. `tests/test_protocol.py` holds the verdict as it is, so that a change of it is seen.
easier if:  `compile` said a verdict of `completes` that is not `proved` as it says the file that it wrote.
