# 035 A listener's own transient error is named by the runtime's entry, not by the plugin that raises it

class:      awkward
doing:      the workshop's listener of `Asking`, which starts a container before each ask that runs commands and fails the ask when Docker does not start it. The scope asks for a transient failure: asked again, then parked, the operator told.
expected:   that the plugin which raises the error could say that it is transient, as the actors' errors are said by `tinderbox.actors`' `TRANSIENT` and `PERMANENT`, which the runtime's default policy takes.
got:        only the runtime's policy says what an error is, and the policy is the `runtime` entry's (034). So two entries must agree: the workshop raises `ContainerNotStarted`, and the deployment must replace Tinderbox's `runtime` plugin with Kindling's subclass that names it. A deployment that keeps `name: runtime` gets no warning: by the rules (RUNTIME-6, ROLE-13, DISP-25), and read from the source, not run, the error is then a fault of the plugin that gave the worker's actor, `worker-agent`, which the kernel marks failed, although the error came from the workshop's listener. The supervisor restarts the worker's plugin, and the turn is owed.
workaround: `kindling.runtime:FactoryRuntime` at the `runtime` entry of `tinderbox.yml` (`src/kindling/runtime.py`, `# friction 034`). Nothing checks that a deployment of Kindling's has it.
easier if:  a plugin could add error classes to the runtime's policy, as it adds tools to a role through `Toolsets`.
