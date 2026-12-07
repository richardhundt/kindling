"""The worker of the protocol ``Work``, as a function.

It stands where an agent with a shell will stand, and answers at once:
for each pass that its turn lets it report, a summary of what it would
have done.  The deployment names it for the role ``Work/worker``:

    - id: worker
      name: function
      config: {role: Work/worker, function: "kindling.worker:worker"}
"""

from __future__ import annotations

from typing import Any

from charter.engine import Engine
from charter.engine.types import Template

from tinderbox.host import Turn


class Worker:
    """An actor of ``Work/worker``.  One step for each thing that a
    subclass might change: which template it answers, and what it says."""

    def __call__(self, turn: Turn) -> Any:
        template = self.chosen(turn["templates"])
        if template is None:
            return None
        return Engine.fill(template, {"patch": self.summary(template)})

    def chosen(self, templates: list[Template]) -> Template | None:
        """The template of ``Patch``, when the turn has one."""
        return next((template for template in templates if template["message"] == "Patch"), None)

    def summary(self, template: Template) -> str:
        """What the worker says it did."""
        given: dict[str, Any] = template["in"]
        attempt: int = given["attempt"]
        title = given["title"]
        fix = given.get("priorFix", "")
        if not fix:
            return f"Pass {attempt} of '{title}': did what the brief asks: {given['brief']}"
        return f"Pass {attempt} of '{title}': fixed what the reviewer asked: {fix}"


worker = Worker()
"""The instance that the deployment names."""


class WorkerBroken(RuntimeError):
    """What the broken worker raises on every turn.  The retry policy of
    the runtime does not name it as a failed turn, so it is a fault of the
    program (``docs/host.md``, DISP-13)."""


class Broken(Worker):
    """A worker that raises on every turn: what the tests put at
    ``Work/worker`` to see a part fail, be restarted, and be given up."""

    def __call__(self, turn: Turn) -> Any:
        raise WorkerBroken(f"the worker is broken: it cannot answer the turn of {turn['role']}")


broken = Broken()
"""The broken instance that a test's deployment names."""
