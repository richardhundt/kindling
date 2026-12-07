"""The planner of the protocol ``Plan``, as a function.

It stands where an agent stands in ``agent.yml``, and reads no knowledge
base: it proposes a task for each component that the goal names, by its id
(``small:board``), one at a time, and then finishes.  The deployment names
it for the role ``Plan/planner``:

    - id: planner
      name: function
      config: {role: Plan/planner, function: "kindling.planner:planner"}
"""

from __future__ import annotations

import re
from typing import Any

from charter.engine import Engine
from charter.engine.types import Template

from tinderbox.host import Turn


class Planner:
    """An actor of ``Plan/planner``.  One step for each thing that a
    subclass might change: which components the goal names, which of them
    are proposed already, and what a proposal says."""

    def __call__(self, turn: Turn) -> Any:
        by = {template["message"]: template for template in turn["templates"]}
        if "Propose" not in by:
            return None
        template = by["Propose"]
        given: dict[str, Any] = template["in"]
        proposed = self.proposed(turn)
        left = [component for component in self.named(given["projectId"], given["goal"]) if component not in proposed]
        if not left:
            return Engine.fill(by["Finish"], {"summary": self.summary(len(proposed))})
        return Engine.fill(template, self.proposal(template, left[0], len(proposed) + 1))

    def named(self, project: str, goal: str) -> list[str]:
        """The ids of the components that the goal names, in its order,
        each once: a word that begins with the project's id and a colon."""
        found = re.findall(rf"{re.escape(project)}:[\w./-]*\w", goal)
        return list(dict.fromkeys(found))

    def proposed(self, turn: Turn) -> list[str]:
        """The component of each task that the planner proposed in this
        plan, from its record: each value of ``componentId``."""
        return [cell["values"]["componentId"] for cell in turn["record"]["cells"] if "componentId" in cell["values"]]

    def proposal(self, template: Template, component: str, number: int) -> dict[str, str]:
        """The values of a proposal: a new taskId, minted from the plan's
        key and the number of the proposal, a title, a brief and the
        component."""
        plan = template["keys"]["planId"]
        name = component.split(":", 1)[1]
        return {"taskId": f"{plan}.{number}", "title": f"Work on {name}", "brief": f"For the goal: {template['in']['goal']}", "componentId": component}

    def summary(self, count: int) -> str:
        return f"Proposed {count} task{'s' if count != 1 else ''}, one for each component that the goal names."


planner = Planner()
"""The instance that the deployment names."""
