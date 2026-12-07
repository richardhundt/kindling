"""Procedural memory plugin exposing git-backed ``SKILL.md`` catalogs to agent roles.

Example deployment configuration::

    - id: skills
      name: kindling.skills:SkillsPlugin
      config:
        directory: harness/skills
        roles: [Work/worker, Work/reviewer, Integrate/resolver]

Each skill lives in ``<directory>/<skill-name>/SKILL.md`` with YAML frontmatter::

    ---
    name: pytest-triage
    description: Fast targeted pytest triage workflow for Python workspaces.
    roles: [Work/worker]         # optional; omit to expose to all configured roles
    tags: [python, testing]      # optional
    ---

    # Pytest Triage
    ...

``SkillsPlugin`` offers a read-only Pydantic AI ``FunctionToolset`` per role
with ``skills_list`` and ``skills_read`` so system prompts remain compact and
agents load procedural guidance on demand. When Tinderbox's ``Toolsets.offer``
supports fingerprints, each role's offered toolset carries a canonical
``skills:sha256:...`` digest so agent ``harness_hash`` telemetry tracks every
skill revision automatically.
"""

from __future__ import annotations

import hashlib
import inspect
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from firebox import Context, Plugin, PluginConfig
from pydantic_ai.toolsets import FunctionToolset

from tinderbox.actors import TurnContext
from tinderbox.runtime import Toolsets


class InvalidSkillError(ValueError):
    """Raised when a ``SKILL.md`` file has invalid frontmatter or duplicate skill names."""


@dataclass(frozen=True)
class Skill:
    """One parsed procedural skill loaded from a ``SKILL.md`` file."""

    name: str
    description: str
    body: str
    path: Path
    roles: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()

    def visible_to(self, role: str) -> bool:
        """Return whether this skill is visible to protocol-qualified ``role``."""
        return len(self.roles) == 0 or role in self.roles


def parse_skill(path: Path) -> Skill:
    """Parse and validate a single ``SKILL.md`` file with YAML frontmatter.

    Raises:
        InvalidSkillError: If frontmatter is missing, malformed, or lacks
            required ``name`` / ``description`` strings.
    """
    text = path.read_text(encoding="utf-8")
    if not text.startswith("---"):
        raise InvalidSkillError(f"{path}: missing YAML frontmatter delimited by '---'")
    parts = text.split("---", 2)
    if len(parts) < 3 or parts[0].strip() != "":
        raise InvalidSkillError(f"{path}: malformed YAML frontmatter")
    try:
        header = yaml.safe_load(parts[1])
    except yaml.YAMLError as error:
        raise InvalidSkillError(f"{path}: invalid YAML frontmatter: {error}") from error
    if not isinstance(header, dict):
        raise InvalidSkillError(f"{path}: frontmatter must be a YAML mapping")

    name = header.get("name")
    description = header.get("description")
    if not isinstance(name, str) or not name.strip():
        raise InvalidSkillError(f"{path}: frontmatter 'name' must be a non-empty string")
    if not isinstance(description, str) or not description.strip():
        raise InvalidSkillError(f"{path}: frontmatter 'description' must be a non-empty string")

    raw_roles = header.get("roles", [])
    if raw_roles is None:
        raw_roles = []
    if not isinstance(raw_roles, list) or not all(isinstance(r, str) and r.strip() for r in raw_roles):
        raise InvalidSkillError(f"{path}: frontmatter 'roles' must be a list of non-empty role names")

    raw_tags = header.get("tags", [])
    if raw_tags is None:
        raw_tags = []
    if not isinstance(raw_tags, list) or not all(isinstance(t, str) and t.strip() for t in raw_tags):
        raise InvalidSkillError(f"{path}: frontmatter 'tags' must be a list of non-empty strings")

    return Skill(
        name=name.strip(),
        description=description.strip(),
        body=parts[2].strip(),
        path=path,
        roles=tuple(r.strip() for r in raw_roles),
        tags=tuple(t.strip() for t in raw_tags),
    )


class SkillCatalog:
    """Directory-backed collection of validated procedural skills."""

    def __init__(self, directory: Path, skills: list[Skill]) -> None:
        self.directory = directory
        self._by_name: dict[str, Skill] = {}
        for skill in sorted(skills, key=lambda s: s.name):
            if skill.name in self._by_name:
                raise InvalidSkillError(f"duplicate skill name '{skill.name}' in {skill.path} and {self._by_name[skill.name].path}")
            self._by_name[skill.name] = skill

    @classmethod
    def load(cls, directory: Path) -> SkillCatalog:
        """Scan ``directory`` for ``*/SKILL.md`` files and return a validated ``SkillCatalog``.

        An absent or empty directory loads cleanly as an empty catalog so
        baseline deployments with zero skills start without friction.
        """
        if not directory.exists():
            return cls(directory, [])
        if not directory.is_dir():
            raise InvalidSkillError(f"skills path {directory} is not a directory")
        found = [parse_skill(path) for path in sorted(directory.glob("*/SKILL.md"))]
        return cls(directory, found)

    def for_role(self, role: str) -> list[Skill]:
        """Return all skills visible to ``role``, sorted by name."""
        return [skill for skill in self._by_name.values() if skill.visible_to(role)]

    def get(self, name: str, *, role: str | None = None) -> Skill | None:
        """Return skill ``name`` if present (and visible to ``role`` when specified)."""
        skill = self._by_name.get(name)
        if skill is None:
            return None
        if role is not None and not skill.visible_to(role):
            return None
        return skill

    def fingerprint(self, role: str | None = None) -> str:
        """Return a canonical ``skills:sha256:...`` digest over skills visible to ``role`` (or all skills)."""
        items = self.for_role(role) if role is not None else list(self._by_name.values())
        payload = [
            {
                "name": s.name,
                "description": s.description,
                "roles": list(s.roles),
                "tags": list(s.tags),
                "body": s.body,
            }
            for s in items
        ]
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return f"skills:sha256:{hashlib.sha256(raw).hexdigest()}"

    def toolset(self, role: str) -> FunctionToolset[TurnContext]:
        """Build a read-only Pydantic AI ``FunctionToolset`` exposing skills visible to ``role``."""
        visible = {skill.name: skill for skill in self.for_role(role)}

        def skills_list() -> list[dict[str, Any]]:
            """List procedural skills available for your role."""
            return [
                {"name": s.name, "description": s.description, "tags": list(s.tags)}
                for s in visible.values()
            ]

        def skills_read(name: str) -> str:
            """Read the full procedural instructions for the named skill."""
            found = visible.get(name)
            if found is None:
                available = ", ".join(sorted(visible)) or "none"
                return f"unknown skill '{name}'; available skills: {available}"
            return found.body

        return FunctionToolset([skills_list, skills_read])


class SkillsConfig(PluginConfig):
    """Configuration for ``SkillsPlugin``."""

    directory: Path = Path("harness/skills")
    """Directory containing ``<skill-name>/SKILL.md`` files (resolved relative to deployment root)."""
    roles: list[str]
    """Protocol-qualified role names offered the read-only skills toolset."""


class SkillsPlugin(Plugin[SkillsConfig]):
    """Firebox plugin offering procedural ``SKILL.md`` catalogs to configured agent roles."""

    needs = (Toolsets,)
    provides = (SkillCatalog,)

    async def mount(self, ctx: Context) -> None:
        toolsets = ctx.get(Toolsets)
        catalog = SkillCatalog.load(ctx.root / self.config.directory)
        ctx.provide(SkillCatalog, catalog)
        supports_fingerprint = "fingerprint" in inspect.signature(toolsets.offer).parameters
        for role in self.config.roles:
            built = catalog.toolset(role)
            if supports_fingerprint:
                await ctx.enter(toolsets.offer([role], built, fingerprint=catalog.fingerprint(role)))
            else:
                await ctx.enter(toolsets.offer([role], built))
