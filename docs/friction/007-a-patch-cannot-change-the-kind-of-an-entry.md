# 007 A patch that gives an entry another plugin keeps the settings of the one before

class:      surprise
doing:      laying the agent over the worker by a named patch: the entry `worker` of `tinderbox.yml`, which is `function`, made `agent` in `agent.yml`
expected:   `firebox/docs/kernel.md`, "Patches": "An entry of a patch with an id that is there changes that entry", and "The name stays unless the patch gives one". So I gave the entry `worker` the name `agent` and the agent's settings, and expected the entry to be the agent with those settings.
got:        `python -m firebox plan apps/kindling/tinderbox.yml --patch try.yml` said `BadEntry: the settings of 'worker' (agent) do not fit: 1 validation error for AgentConfig function Extra inputs are not permitted`. The object of `config` is laid over member by member, as the document says, so the function's `function` stays under the agent; no form of a patch takes a member away.
workaround: `agent.yml` disables `worker` and adds an entry of its own, `worker-agent`, for the same role. The id that an operator sees is then another one for the agent than for the function.
easier if:  a sentence in `firebox/docs/kernel.md` that a patch which changes `name` is laid over the old settings too, and to disable the entry and add another; or a patch that gives a new `name` starting from empty settings.
