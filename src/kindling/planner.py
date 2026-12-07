"""Function-based planner actor for the ``Plan`` protocol.

Used as a deterministic offline fallback when ``agent.yml`` is not applied.
Without querying the knowledge base, it proposes one task per component ID
mentioned in the goal (for example ``small:board``) and then sends ``Finish``:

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
    """Actor for ``Plan/planner``. Subclasses can override ``named``,
    ``proposed``, or ``proposal`` to customize component extraction and task
    generation."""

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
        """Extract unique component IDs prefixed with ``<project>:`` from
        *goal*, preserving first-seen order."""
        found = re.findall(rf"{re.escape(project)}:[\w./-]*\w", goal)
        return list(dict.fromkeys(found))

    def proposed(self, turn: Turn) -> list[str]:
        """Return all ``componentId`` values already proposed in *turn*'s record."""
        return [cell["values"]["componentId"] for cell in turn["record"]["cells"] if "componentId" in cell["values"]]

    def proposal(self, template: Template, component: str, number: int) -> dict[str, str]:
        """Build a ``Propose`` payload for *component* with ``taskId``
        ``<planId>.<number>``."""
        plan = template["keys"]["planId"]
        name = component.split(":", 1)[1]
        return {"taskId": f"{plan}.{number}", "title": f"Work on {name}", "brief": f"For the goal: {template['in']['goal']}", "componentId": component}

    def summary(self, count: int) -> str:
        return f"Proposed {count} task{'s' if count != 1 else ''}, one for each component that the goal names."


planner = Planner()
"""Default ``Planner`` instance referenced in ``tinderbox.yml``."""
