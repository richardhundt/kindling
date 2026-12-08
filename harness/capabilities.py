"""Ring 1 Pydantic AI capabilities for Kindling harness evolution.

Add small, unit-tested ``AbstractCapability`` subclasses here (for example:
tool-output shaping, command loop detection, context compaction, or pre-``Patch``
landing gates) and reference them from ``AgentConfig.capabilities`` in a
Firebox patch overlay.
"""

from __future__ import annotations

from kindling.capabilities import TurnBudget, turn_budget
from kindling.verifiers import SkillVerifierCapability, skill_verifiers

__all__ = ["SkillVerifierCapability", "TurnBudget", "skill_verifiers", "turn_budget"]
