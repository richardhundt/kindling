"""Function-based worker actor for the ``Work`` protocol.

Used as a fast, deterministic fallback when no LLM agent is mounted for
``Work/worker``. On each turn, it immediately returns a summary of the pass:

    - id: worker
      name: function
      config: {role: Work/worker, function: "kindling.worker:worker"}
"""

from __future__ import annotations

from typing import Any

from charter.engine import Engine
from charter.engine.types import Template

from tinderbox.host import Turn


class Specifier:
    """Deterministic offline fallback actor for ``Work/specifier``.

    Used in ``tinderbox.yml`` and tests when no LLM agent is mounted for
    ``Work/specifier``; immediately forwards the brief (and ``priorFix`` when
    present) as ``Specified.spec``.
    """

    def __call__(self, turn: Turn) -> Any:
        template = next((t for t in turn["templates"] if t["message"] == "Specified"), None)
        if template is None:
            return None
        given: dict[str, Any] = template["in"]
        fix = given.get("priorFix", "")
        if fix:
            spec = f"Address reviewer feedback on '{given['title']}': {fix}"
        else:
            spec = f"Implement '{given['title']}': {given['brief']}"
        return Engine.fill(template, {"spec": spec})


specifier = Specifier()
"""Default ``Specifier`` instance referenced in ``tinderbox.yml``."""


class Explorer:
    """Deterministic offline fallback actor for ``Work/explorer``.

    Used in ``tinderbox.yml`` and tests when no LLM agent is mounted for
    ``Work/explorer``; answers ``Mapped`` with an initial dossier, ``Revised``
    with a gap-closing addendum, and ``Explored`` with targeted findings.
    """

    def __call__(self, turn: Turn) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        if "Mapped" in by:
            template = by["Mapped"]
            given: dict[str, Any] = template["in"]
            spec = given.get("spec") or given.get("brief") or ""
            return Engine.fill(template, {"dossier": f"Exploration dossier for '{given['title']}': {spec}"})
        if "Revised" in by:
            template = by["Revised"]
            given = template["in"]
            gaps = given.get("revisionGaps") or ""
            return Engine.fill(template, {"revisedDossier": f"Resolved revision gaps: {gaps}"})
        if "Explored" in by:
            template = by["Explored"]
            given = template["in"]
            query = given.get("exploreQuery") or ""
            return Engine.fill(template, {"exploreFindings": f"Exploration findings for '{query}'"})
        return None


explorer = Explorer()
"""Default ``Explorer`` instance referenced in ``tinderbox.yml``."""


class Challenger:
    """Deterministic offline fallback actor for ``Work/challenger``."""

    def __call__(self, turn: Turn) -> Any:
        template = next((t for t in turn["templates"] if t["message"] == "Critiqued"), None)
        if template is None:
            return None
        return Engine.fill(template, {"critique": "No blockers found in offline fallback."})


challenger = Challenger()
"""Default ``Challenger`` instance referenced in ``tinderbox.yml``."""


class Readiness:
    """Deterministic offline fallback actor for ``Work/readiness``."""

    def __call__(self, turn: Turn) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        if "Approved" in by:
            return Engine.fill(by["Approved"], {"reviewNotes": "Approved in offline fallback."})
        if "ApprovedAfterRevision" in by:
            return Engine.fill(by["ApprovedAfterRevision"], {"reviewNotes": "Approved after revision in offline fallback."})
        return None


readiness = Readiness()
"""Default ``Readiness`` instance referenced in ``tinderbox.yml``."""


class Worker:
    """Actor for ``Work/worker``. Subclasses can override ``chosen`` to select
    a template or ``summary`` to customize the patch text."""

    def __call__(self, turn: Turn) -> Any:
        template = self.chosen(turn["templates"])
        if template is None:
            return None
        return Engine.fill(template, {"patch": self.summary(template)})

    def chosen(self, templates: list[Template]) -> Template | None:
        """Return ``Patch`` or ``PatchAfterExplore`` from *templates*, or ``None`` if absent."""
        return next((template for template in templates if template["message"] in ("Patch", "PatchAfterExplore")), None)

    def summary(self, template: Template) -> str:
        """Build the patch summary string for *template*."""
        given: dict[str, Any] = template["in"]
        attempt: int = given["attempt"]
        title = given["title"]
        fix = given.get("priorFix", "")
        if not fix:
            return f"Pass {attempt} of '{title}': did what the brief asks: {given['brief']}"
        return f"Pass {attempt} of '{title}': fixed what the reviewer asked: {fix}"


worker = Worker()
"""Default ``Worker`` instance referenced in ``tinderbox.yml``."""


class WorkerBroken(RuntimeError):
    """Unclassified error raised on every turn by ``Broken`` to exercise
    supervisor restart and give-up behavior (``docs/host.md``, DISP-13)."""


class Broken(Worker):
    """Test actor for ``Work/worker`` that always raises ``WorkerBroken`` so
    supervision tests can observe part failure, restarts, and give-up."""

    def __call__(self, turn: Turn) -> Any:
        raise WorkerBroken(f"the worker is broken: it cannot answer the turn of {turn['role']}")


broken = Broken()
"""Default ``Broken`` instance used by supervision tests."""
