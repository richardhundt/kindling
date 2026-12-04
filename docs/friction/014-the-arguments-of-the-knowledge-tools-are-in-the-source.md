# 014 The arguments of the knowledge tools are written only in the source

class:      docs
doing:      the model of the tests at the worker (`tests/scripted.py`), which calls `knowledge_neighbours` for the task's component, the component's documents and a document's sections, as a model would
expected:   the arguments of each tool in `docs/tools.md`, beside the table of the five tools. It says of `knowledge_neighbours` only "The entities one link away, in either direction", and in "Choices that Claude made" that "what it is told of an argument is in the method's docstring".
got:        the names and their meaning are in `src/tinderbox/tools/knowledge.py`, `KnowledgeTools.neighbours(ctx, type, id, relationship, incoming=False)`: `relationship` must be named, and `incoming` is the direction, the entities that link to this one. A model is told them by the tool's schema; a programmer who scripts a model, or who writes Kindling's prompt about which relationship to follow in which direction (`prompts/worker/instructions.jinja`), reads the source. I also read Tinderbox's `tests/runtime/runtime_data.py` to see what a tool's return looks like to a `FunctionModel` (the list of entities as `model_dump` gives them).
workaround: none in the code; I read the source.
easier if:  each tool's arguments in the table of `docs/tools.md`, and one example of a call and what it returns.
