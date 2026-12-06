"""Tinderbox's runtime plugin, with one transient failure more: an ask
whose container Docker did not start.

    - id: runtime
      name: kindling.runtime:FactoryRuntime
      config:
        protocols: [...]
        retry: {attempts: 3, delay: 1.0}

The workshop's listener of ``Dispatching`` starts a container before each ask
that runs commands, and raises ``ContainerNotStarted`` when Docker does
not start it.  The listener is around the actor, so the error is the
ask's, and the retry policy says what becomes of it: with this plugin the
turn is asked again, ``retry.attempts`` times in all, and then parked, and
the operator is told, as for a model endpoint that does not answer.  With
Tinderbox's own ``runtime`` the error would be a fault of the actor's
plugin.
"""

from __future__ import annotations

from dataclasses import replace

from tinderbox.host import RetryPolicy
from tinderbox.runtime import ProtocolRuntime

from kindling.sandbox import ContainerNotStarted


class FactoryRuntime(ProtocolRuntime):
    """The runtime, whose retry policy also names ``ContainerNotStarted``
    as transient."""

    def policy(self) -> RetryPolicy:
        # The step is named in ProtocolRuntime's docstring, not in docs/runtime.md.
        # friction 034
        given = super().policy()
        return replace(given, transient=(*given.transient, ContainerNotStarted))
