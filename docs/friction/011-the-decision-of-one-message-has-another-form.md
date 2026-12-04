# 011 The decision of a role that can send one message is not in the form that the document gives

class:      docs
doing:      the model of the tests at the worker (`tests/scripted.py`), Pydantic AI's `FunctionModel`, which answers the decision with a patch; the worker can send one message in each of its turns, `Patch1`, `Patch2` or `Patch3`
expected:   `docs/fillers.md`, "The rules of the harness": "On the wire the schema of the decision is in Pydantic AI's form for one of several outputs: `{"result": {"kind": "Approve", "data": {...}}}`". I answered in that form, from the schema in `info.model_request_parameters.output_object`, as the example's model in `tests/runtime/runtime_data.py` does.
got:        `KeyError: 'result'` in my model, and the deployment stopped: with one message the schema is the transaction itself (its `properties` are `protocol`, `message`, `keys`, `out`), and the answer is the transaction with no `result` around it. Found in `src/tinderbox/fillers/agent.py`, `output`: one `StructuredDict` for each message inside a `NativeOutput`, which Pydantic AI wraps in `result` only when there are two or more. The document's words "for one of several outputs" say it, read again, and nothing says what one output is.
workaround: `tests/scripted.py`, `Script.decide`, marked `# friction 011`, reads both forms. A real model is told the schema by the endpoint and is not hit.
easier if:  a sentence in `docs/fillers.md` beside that line: with one message the answer is the transaction itself.
