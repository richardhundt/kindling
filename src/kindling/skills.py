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
from collections.abc import Collection, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import yaml
from firebox import Context, Plugin, PluginConfig
from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, ModelResponse, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models import ModelRequestContext
from pydantic_ai.toolsets import FunctionToolset

from tinderbox.actors import TurnContext
from tinderbox.runtime import Toolsets


class InvalidSkillError(ValueError):
    """Raised when a ``SKILL.md`` file has invalid frontmatter or duplicate skill names."""


VALID_VERIFIER_KINDS: frozenset[str] = frozenset({"tool_after_edit", "forbid_paths", "command", "rubric"})


@dataclass(frozen=True)
class SkillVerifier:
    """One guardrail verifier attached to a procedural ``Skill``.

    Supported kinds:
    - ``tool_after_edit``: runtime/trace check requiring ``tool`` (e.g. ``shell_run``)
      to run after the last file edit before concluding.
    - ``forbid_paths``: deterministic pre-merge/audit check blocking edits matching
      glob ``patterns``.
    - ``command``: deterministic pre-merge/audit shell command that must exit 0.
    - ``rubric``: yes/no checklist ``question`` evaluated by a fast judge model.
    """

    id: str
    kind: str
    tool: str | None = None
    patterns: tuple[str, ...] = ()
    command: str | None = None
    question: str | None = None
    message: str = ""


@dataclass(frozen=True)
class Skill:
    """One parsed procedural skill loaded from a ``SKILL.md`` file."""

    name: str
    description: str
    body: str
    path: Path
    roles: tuple[str, ...] = ()
    tags: tuple[str, ...] = ()
    when: tuple[str, ...] = ()
    """Optional deterministic push triggers (e.g. ``('always',)``, ``('root_decompose',)``, ``('leaf',)``, ``('reduce',)``)."""
    verifiers: tuple[SkillVerifier, ...] = ()

    def visible_to(self, role: str) -> bool:
        """Return whether this skill is visible to protocol-qualified ``role``."""
        return len(self.roles) == 0 or role in self.roles


def _parse_verifiers(path: Path, raw: Any) -> tuple[SkillVerifier, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise InvalidSkillError(f"{path}: frontmatter 'verifiers' must be a list")
    parsed: list[SkillVerifier] = []
    seen_ids: set[str] = set()
    for idx, item in enumerate(raw):
        if not isinstance(item, dict):
            raise InvalidSkillError(f"{path}: verifier[{idx}] must be a mapping")
        vid = item.get("id")
        kind = item.get("kind")
        if not isinstance(vid, str) or not vid.strip():
            raise InvalidSkillError(f"{path}: verifier[{idx}] missing non-empty 'id'")
        vid = vid.strip()
        if vid in seen_ids:
            raise InvalidSkillError(f"{path}: duplicate verifier id {vid!r}")
        seen_ids.add(vid)
        if not isinstance(kind, str) or kind not in VALID_VERIFIER_KINDS:
            raise InvalidSkillError(f"{path}: verifier {vid!r} has invalid kind {kind!r} (expected one of {sorted(VALID_VERIFIER_KINDS)})")
        tool = item.get("tool")
        patterns = item.get("patterns")
        command = item.get("command")
        question = item.get("question")
        message = str(item.get("message") or "").strip()

        if kind == "tool_after_edit" and (not isinstance(tool, str) or not tool.strip()):
            raise InvalidSkillError(f"{path}: verifier {vid!r} (tool_after_edit) requires non-empty 'tool'")
        if kind == "forbid_paths":
            if not isinstance(patterns, list) or not patterns or not all(isinstance(p, str) and p.strip() for p in patterns):
                raise InvalidSkillError(f"{path}: verifier {vid!r} (forbid_paths) requires non-empty list 'patterns'")
        if kind == "command" and (not isinstance(command, str) or not command.strip()):
            raise InvalidSkillError(f"{path}: verifier {vid!r} (command) requires non-empty 'command'")
        if kind == "rubric" and (not isinstance(question, str) or not question.strip()):
            raise InvalidSkillError(f"{path}: verifier {vid!r} (rubric) requires non-empty 'question'")

        parsed.append(
            SkillVerifier(
                id=vid,
                kind=kind,
                tool=tool.strip() if isinstance(tool, str) else None,
                patterns=tuple(p.strip() for p in patterns) if isinstance(patterns, list) else (),
                command=command.strip() if isinstance(command, str) else None,
                question=question.strip() if isinstance(question, str) else None,
                message=message,
            )
        )
    return tuple(parsed)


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

    raw_when = header.get("when", [])
    if raw_when is None:
        raw_when = []
    elif isinstance(raw_when, str):
        raw_when = [raw_when]
    if not isinstance(raw_when, list) or not all(isinstance(w, str) and w.strip() for w in raw_when):
        raise InvalidSkillError(f"{path}: frontmatter 'when' must be a string or list of non-empty phase names")

    verifiers = _parse_verifiers(path, header.get("verifiers"))

    return Skill(
        name=name.strip(),
        description=description.strip(),
        body=parts[2].strip(),
        path=path,
        roles=tuple(r.strip() for r in raw_roles),
        tags=tuple(t.strip() for t in raw_tags),
        when=tuple(w.strip() for w in raw_when),
        verifiers=verifiers,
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

    def pushed_for(self, role: str, *, phases: Collection[str] = ()) -> list[Skill]:
        """Return skills visible to ``role`` that should be deterministically pushed
        for ``phases`` (matching ``'always'`` or any phase in ``phases``)."""
        phase_set = set(phases)
        return [
            skill
            for skill in self._by_name.values()
            if skill.visible_to(role) and skill.when and ("always" in skill.when or bool(phase_set.intersection(skill.when)))
        ]

    def pull_for(self, role: str) -> list[Skill]:
        """Return skills visible to ``role`` that are loaded on demand (not ``when: [always]``)."""
        return [skill for skill in self._by_name.values() if skill.visible_to(role) and "always" not in skill.when]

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
                "when": list(s.when),
                "body": s.body,
                "verifiers": [
                    {
                        "id": v.id,
                        "kind": v.kind,
                        "tool": v.tool,
                        "patterns": list(v.patterns),
                        "command": v.command,
                        "question": v.question,
                        "message": v.message,
                    }
                    for v in s.verifiers
                ],
            }
            for s in items
        ]
        raw = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
        return f"skills:sha256:{hashlib.sha256(raw).hexdigest()}"

    def toolset(self, role: str) -> FunctionToolset[TurnContext]:
        """Build a read-only Pydantic AI ``FunctionToolset`` exposing skills visible to ``role``."""
        visible = {skill.name: skill for skill in self.for_role(role)}

        def skills_list(tag: str = "") -> list[dict[str, Any]]:
            """List procedural skills available for your role (optional *tag* filter)."""
            clean = (tag or "").strip().lower()
            return [
                {"name": s.name, "description": s.description, "tags": list(s.tags)}
                for s in visible.values()
                if not clean or any(t.lower() == clean for t in s.tags)
            ]

        def skills_read(name: str) -> str:
            """Read the full procedural instructions for the named skill."""
            found = visible.get(name)
            if found is None:
                available = ", ".join(sorted(visible)) or "none"
                return f"unknown skill '{name}'; available skills: {available}"
            return found.body

        return FunctionToolset([skills_list, skills_read])


def render_prehydrated_skills(skills: Sequence[Skill]) -> str:
    """Format pre-hydrated procedural skills pushed into an agent's opening turn."""
    if not skills:
        return ""
    blocks = [
        "## Pre-Hydrated Procedural Skill(s)\n"
        "*Loaded automatically from `harness/skills/` — already active in your context; do not call `skills_read` for these.*"
    ]
    for skill in skills:
        blocks.append(f"### Skill: `{skill.name}`\n\n{skill.body}")
    return "\n\n".join(blocks)


class SkillHydrationCapability(AbstractCapability[Any]):
    """Ring 1 capability that pre-hydrates ``when: [always]`` (or phase-matched) skills
    directly into an agent's opening request so it starts with procedural memory loaded
    without burning a proactive ``skills_read`` tool turn.

    Supports two injection modes:
    - ``simulated_tool=False`` (default): appends a formatted ``UserPromptPart`` block
      (universal across all providers, structured-output agents, and tool-hidden roles).
    - ``simulated_tool=True``: injects a synthetic ``skills_read(name)`` tool-call /
      tool-return pair right before the opening user prompt (for agents whose toolset
      exposes ``skills_read``).
    """

    def __init__(
        self,
        catalog: SkillCatalog,
        role: str,
        *,
        phases: Collection[str] = (),
        simulated_tool: bool = False,
    ) -> None:
        self._catalog = catalog
        self._role = role
        self._phases = tuple(phases)
        self._simulated_tool = simulated_tool

    def _active_skills(self) -> list[Skill]:
        return self._catalog.pushed_for(self._role, phases=self._phases)

    @staticmethod
    def _already_hydrated(messages: Sequence[Any], skills: Sequence[Skill]) -> bool:
        markers = [f"### Skill: `{s.name}`" for s in skills]
        for msg in messages:
            for part in getattr(msg, "parts", ()):
                content = getattr(part, "content", None)
                if isinstance(content, str) and any(m in content for m in markers):
                    return True
                if isinstance(part, ToolReturnPart) and part.tool_name == "skills_read":
                    return True
        return False

    async def before_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        if request_context.model_request_parameters.output_object is not None and not self._role.startswith("Reflector/"):
            return request_context
        if ctx.usage.requests != 0:
            return request_context
        skills = self._active_skills()
        if not skills or self._already_hydrated(request_context.messages, skills):
            return request_context

        messages = list(request_context.messages)
        if self._simulated_tool:
            call_parts = [
                ToolCallPart(tool_name="skills_read", args={"name": s.name}, tool_call_id=f"prehydrate_skill_{idx}")
                for idx, s in enumerate(skills, start=1)
            ]
            return_parts = [
                ToolReturnPart(tool_name="skills_read", content=s.body, tool_call_id=f"prehydrate_skill_{idx}")
                for idx, s in enumerate(skills, start=1)
            ]
            prefix = [ModelResponse(parts=call_parts), ModelRequest(parts=return_parts)]
            if messages and isinstance(messages[0], ModelRequest):
                # Keep opening UserPromptPart first, followed by simulated invocation, then any tail.
                messages = [messages[0], *prefix, *messages[1:]]
            else:
                messages = [*prefix, *messages]
            return replace(request_context, messages=messages)

        rendered = render_prehydrated_skills(skills)
        if messages and isinstance(messages[-1], ModelRequest):
            last = messages[-1]
            messages[-1] = replace(last, parts=[*last.parts, UserPromptPart(content=rendered)])
        else:
            messages.append(ModelRequest(parts=[UserPromptPart(content=rendered)]))
        return replace(request_context, messages=messages)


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
