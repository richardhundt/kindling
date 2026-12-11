"""Deterministic neuro-symbolic KB pre-hydration for agent turns ("push, don't pull").

At turn start (``ctx.usage.requests == 0``), ``KbHydrationCapability`` traverses
the Knowledge Base graph once for the active ``Task`` and pushes a compact
symbolic briefing directly into the opening request:

- ``AcceptanceCriterion`` checklist (typed: ``test | command | rubric | hitl``)
- Prior ``PassNote`` records (completed work, remaining work, and **dead ends**)
- Linked ``Component`` metadata (``code``, ``test_cmd``, ``invariants``, ``Document`` paths)
- Applicable ``Convention`` / ``pitfall`` / ``invariant`` nodes (component & project scope)

When nothing is linked yet, it explicitly says so in one line so the model
skips redundant ``knowledge_*`` tool probing and goes straight to the workspace.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from datetime import datetime
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext
from tinderbox.knowledge import Entity, Knowledge, NotFoundError, Ontology, Ref
from tinderbox.service import KnowledgeService
from tinderbox.tools.knowledge import DESCRIPTIONS as _KB_DEFAULT_DESCRIPTIONS
from tinderbox.tools.knowledge import KnowledgeTools
from tinderbox.tools.plugin import KnowledgeToolsPlugin

from kindling.medallion import TIER_RANK, entity_tier, is_binding_convention, is_valid_at
from kindling.workspace import parse_pass_id

_CONVENTION_PRIORITY = {"invariant": 0, "pitfall": 1, "convention": 2}
_CATALOG_ROLES = {"specifier", "planner", "classifier"}


def _turn_values(turn: dict[str, Any]) -> dict[str, Any]:
    """Flatten cell values from a Tinderbox turn record into one lookup dict."""
    merged: dict[str, Any] = {}
    record = turn.get("record") or {}
    for cell in record.get("cells") or []:
        values = cell.get("values") or {}
        if isinstance(values, dict):
            merged.update(values)
    return merged


def _task_id_from_turn(turn: dict[str, Any]) -> str | None:
    values = _turn_values(turn)
    tid = values.get("taskId")
    if isinstance(tid, str) and tid.strip():
        return tid.strip()
    pid = values.get("passId")
    if isinstance(pid, str) and pid.strip():
        try:
            task, _ = parse_pass_id(pid)
            return task
        except Exception:
            pass
    return None


def _project_id_from_turn(turn: dict[str, Any]) -> str | None:
    values = _turn_values(turn)
    pid = values.get("projectId")
    if isinstance(pid, str) and pid.strip():
        return pid.strip()
    return None


def _target_files_from_turn(turn: dict[str, Any]) -> list[str]:
    values = _turn_values(turn)
    raw = values.get("targetFiles")
    if isinstance(raw, list):
        return [str(p).strip() for p in raw if isinstance(p, str) and p.strip()]
    return []


def _role_short_name(turn: dict[str, Any]) -> str:
    role = turn.get("role")
    if isinstance(role, str) and role:
        return role.rsplit("/", 1)[-1]
    return ""


def _norm_rel_path(path: str) -> str:
    return path.strip().lstrip("./").rstrip("/")


def render_ontology_summary(ontology: Ontology, readable_types: Iterable[str] | None = None) -> str:
    """Tier 0: generate a compact, prefix-stable Markdown table from ``ontology``."""
    allowed = set(readable_types) if readable_types is not None else {et.label for et in ontology.entity_types}
    types = [et for et in ontology.entity_types if et.label in allowed]
    if not types:
        return ""
    lines = [
        "### Knowledge Base Schema (read-only via `knowledge_*` tools)",
        "Repository code and docs live in Git (`shell_*` / `review_*`). Use the KB only for factory state (`Task`, `AcceptanceCriterion`), cross-run memory (`PassNote`, `Convention`), and pre-indexed `primitives.yaml` maps (`Component`, `Document`, `Section`) not already pushed in your Symbolic Context. Authority tiers: `gold` = canon, `silver` = empirically verified, `bronze` = ephemeral/non-binding (ignore `revoked`/`superseded`/`expired` records). Fetch a known entity by id with `knowledge_get(type, id)`.",
        "| Entity | Purpose | Relationships |",
        "| --- | --- | --- |",
    ]
    for et in types:
        purpose = (et.description or "").strip() or ", ".join(p.name for p in et.properties[:4])
        rels: list[str] = []
        for rel in ontology.relationships:
            if rel.source == et.label and rel.target in allowed:
                rels.append(f"`{rel.type} -> {rel.target}`")
            elif rel.target == et.label and rel.source in allowed:
                rels.append(f"`<- {rel.type} {rel.source}`")
        lines.append(f"| `{et.label}` | {purpose} | {', '.join(rels) if rels else '—'} |")
    return "\n".join(lines)


def match_components_by_paths(components: Sequence[Entity], paths: Sequence[str]) -> list[Entity]:
    """Tier 2: longest-prefix match of ``paths`` against ``Component.code`` ownership roots."""
    norm_paths = [_norm_rel_path(p) for p in paths if p and p.strip()]
    if not norm_paths or not components:
        return []
    matched: dict[str, Entity] = {}
    for target in norm_paths:
        best_len = 0
        best_comps: list[Entity] = []
        for comp in components:
            roots = comp.properties.get("code")
            if not isinstance(roots, list):
                continue
            for raw_root in roots:
                if not isinstance(raw_root, str):
                    continue
                root = _norm_rel_path(raw_root)
                if not root:
                    continue
                if target == root or target.startswith(root + "/"):
                    if len(root) > best_len:
                        best_len = len(root)
                        best_comps = [comp]
                    elif len(root) == best_len:
                        best_comps.append(comp)
        for comp in best_comps:
            matched[comp.id] = comp
    return sorted(matched.values(), key=lambda e: e.id)


async def hydrate_project_catalog(
    knowledge: Knowledge | KnowledgeService,
    project_id: str,
    *,
    max_components: int = 40,
    as_of: datetime | None = None,
) -> str:
    """Tier 1: compact 1-line-per-component project map for Plan / Triage / Specifier turns."""
    if isinstance(knowledge, KnowledgeService):
        knowledge = knowledge.knowledge
    components = [
        c
        for c in await _safe_neighbours(knowledge, Ref(type="Project", id=project_id), "part_of", incoming=True)
        if is_valid_at(c, as_of=as_of)
    ]
    if not components:
        return ""
    ordered = sorted(components, key=lambda e: (str(e.properties.get("group") or ""), e.id))
    shown = ordered[:max_components]
    lines = [f"### Project Component Map (`{project_id}`)"]
    for comp in shown:
        p = comp.properties
        group = p.get("group")
        code = p.get("code")
        roots = ", ".join(f"`{c}`" for c in code[:4]) if isinstance(code, list) and code else ""
        summary = str(p.get("summary") or "").strip()
        if len(summary) > 140:
            summary = summary[:137].rstrip() + "..."
        head = f"- `{comp.id}`"
        if group:
            head += f" ({group})"
        if roots:
            head += f" — {roots}"
        if summary:
            head += f": {summary}"
        lines.append(head)
    if len(ordered) > max_components:
        lines.append(f"- *(+{len(ordered) - max_components} more components — use `knowledge_search` to inspect)*")
    return "\n".join(lines)


async def _safe_neighbours(knowledge: Knowledge, ref: Ref, rel: str, *, incoming: bool = False) -> list[Entity]:
    try:
        return await knowledge.neighbours(ref, rel, incoming=incoming)
    except Exception:
        return []


async def hydrate_task_context(
    knowledge: Knowledge | KnowledgeService,
    task_id: str,
    *,
    target_files: Sequence[str] = (),
    project_id: str | None = None,
    include_project_catalog: bool = False,
    max_conventions_per_component: int = 8,
    max_project_conventions: int = 6,
    max_pass_notes: int = 5,
    as_of: datetime | None = None,
) -> str:
    """Query the KB graph for ``task_id`` and format a compact symbolic briefing.

    Combines explicit ``Task --[about]--> Component`` links with Tier-2
    longest-prefix matching of ``target_files`` against ``Component.code``.
    Enforces medallion authority tiers and valid-time ``as_of`` filtering:
    only active, non-expired ``gold`` and ``silver`` conventions are hydrated;
    ``bronze`` conventions are never hydrated as binding rules, and ``PassNote``
    entries are bounded by TTL and labeled as ephemeral non-binding memory.
    """
    if isinstance(knowledge, KnowledgeService):
        knowledge = knowledge.knowledge
    task_ref = Ref(type="Task", id=task_id)
    sections: list[str] = []

    projects = await _safe_neighbours(knowledge, task_ref, "of_project", incoming=False)
    proj_ids = [p.id for p in projects]
    if project_id and project_id not in proj_ids:
        proj_ids.append(project_id)

    # Tier 1: Optional project-wide compact component catalog (Plan / Triage / Specifier).
    if include_project_catalog:
        for pid in proj_ids:
            catalog = await hydrate_project_catalog(knowledge, pid, as_of=as_of)
            if catalog:
                sections.append(catalog)

    # 1. Typed Acceptance Criteria (criterion_of -> Task)
    criteria = await _safe_neighbours(knowledge, task_ref, "criterion_of", incoming=True)
    if criteria:
        lines = ["### Acceptance Criteria"]
        for c in sorted(criteria, key=lambda e: e.id):
            p = c.properties
            status = p.get("status") or "pending"
            kind = p.get("kind") or "test"
            stmt = p.get("statement") or ""
            cmd = p.get("check_cmd")
            ev = p.get("evidence")
            line = f"- [{status}] `{c.id}` ({kind}): {stmt}"
            if cmd:
                line += f" | check: `{cmd}`"
            if ev:
                line += f" | evidence: {str(ev)[:160]}"
            lines.append(line)
        sections.append("\n".join(lines))

    # 2. Prior Pass Notes & Dead Ends (note_of -> Task), capped to latest K valid passes.
    notes = [
        n
        for n in await _safe_neighbours(knowledge, task_ref, "note_of", incoming=True)
        if is_valid_at(n, as_of=as_of)
    ]
    if notes:
        ordered_notes = sorted(notes, key=lambda e: (int(e.properties.get("attempt") or 0), e.id))[-max_pass_notes:]
        lines = ["### Prior Pass Notes & Dead Ends [bronze · ephemeral, non-binding — do not repeat failed approaches]"]
        for n in ordered_notes:
            p = n.properties
            attempt = p.get("attempt")
            commit = p.get("commit") or ""
            header = f"- Pass {attempt or n.id}" + (f" ({str(commit)[:8]})" if commit else "") + ":"
            parts = [header]
            if p.get("completed"):
                parts.append(f"  - Completed: {p['completed']}")
            if p.get("remaining"):
                parts.append(f"  - Remaining: {p['remaining']}")
            if p.get("dead_ends"):
                parts.append(f"  - Dead ends: {p['dead_ends']}")
            lines.append("\n".join(parts))
        sections.append("\n".join(lines))

    # 3. Linked + Tier-2 path-matched Components, Test Commands, Invariants, Docs & Conventions
    components_by_id: dict[str, Entity] = {
        comp.id: comp
        for comp in await _safe_neighbours(knowledge, task_ref, "about", incoming=False)
        if is_valid_at(comp, as_of=as_of)
    }
    if target_files and proj_ids:
        project_components: list[Entity] = []
        for pid in proj_ids:
            project_components.extend(
                c
                for c in await _safe_neighbours(knowledge, Ref(type="Project", id=pid), "part_of", incoming=True)
                if is_valid_at(c, as_of=as_of)
            )
        for comp in match_components_by_paths(project_components, target_files):
            components_by_id.setdefault(comp.id, comp)

    def _conv_sort_key(e: Entity) -> tuple[int, int, str]:
        tier = entity_tier(e, default="silver")
        kind = str(e.properties.get("kind") or "convention")
        return (TIER_RANK.get(tier, 9), _CONVENTION_PRIORITY.get(kind, 9), e.id)

    components = sorted(components_by_id.values(), key=lambda e: e.id)
    conventions: list[Entity] = []
    if components:
        lines = ["### Linked Component(s)"]
        for comp in components:
            p = comp.properties
            name = p.get("name") or comp.id
            summary = p.get("summary") or ""
            comp_tier = entity_tier(comp, default="gold")
            lines.append(f"- [{comp_tier}] `{comp.id}` ({name})" + (f": {summary}" if summary else ""))
            if p.get("code"):
                lines.append(f"  - Code: {p['code']}")
            if p.get("test_cmd"):
                lines.append(f"  - Fast test command: `{p['test_cmd']}`")
            if p.get("invariants"):
                lines.append(f"  - Invariants: {p['invariants']}")
            docs = [
                d
                for d in await _safe_neighbours(knowledge, Ref(type="Component", id=comp.id), "describes", incoming=True)
                if is_valid_at(d, as_of=as_of)
            ]
            if docs:
                doc_parts: list[str] = []
                for doc in sorted(docs, key=lambda e: e.id):
                    label = f"`{doc.properties.get('path') or doc.id}`"
                    doc_sections = [
                        s
                        for s in await _safe_neighbours(knowledge, Ref(type="Document", id=doc.id), "section_of", incoming=True)
                        if is_valid_at(s, as_of=as_of)
                    ]
                    if doc_sections:
                        headings = [
                            str(s.properties.get("heading") or "").strip()
                            for s in sorted(doc_sections, key=lambda s: int(s.properties.get("position") or 0))
                            if s.properties.get("heading")
                        ][:5]
                        if headings:
                            label += f" ({'; '.join(headings)})"
                    doc_parts.append(label)
                lines.append(f"  - Docs: {', '.join(doc_parts)}")
            comp_convs = [
                c
                for c in await _safe_neighbours(knowledge, Ref(type="Component", id=comp.id), "applies_to", incoming=True)
                if is_binding_convention(c, as_of=as_of)
            ]
            comp_convs.sort(key=_conv_sort_key)
            conventions.extend(comp_convs[:max_conventions_per_component])
        sections.append("\n".join(lines))

    # 4. Project-level Conventions / Pitfalls (capped per project; Bronze & invalid excluded)
    for pid in proj_ids:
        proj_convs = [
            c
            for c in await _safe_neighbours(knowledge, Ref(type="Project", id=pid), "applies_to_project", incoming=True)
            if is_binding_convention(c, as_of=as_of)
        ]
        proj_convs.sort(key=_conv_sort_key)
        conventions.extend(proj_convs[:max_project_conventions])

    if conventions:
        seen: set[str] = set()
        lines = ["### Conventions, Invariants & Known Pitfalls"]
        for conv in sorted(conventions, key=_conv_sort_key):
            if conv.id in seen:
                continue
            seen.add(conv.id)
            p = conv.properties
            tier = entity_tier(conv, default="silver")
            tier_badge = "gold · canon" if tier == "gold" else "silver · verified"
            kind = p.get("kind") or "convention"
            grounding = str(p.get("grounding") or "").strip()
            line = f"- [{tier_badge}] [{kind}] `{conv.id}`: {p.get('summary', '')}"
            if grounding:
                line += f" *(grounding: `{grounding}`)*"
            lines.append(line)
        sections.append("\n".join(lines))

    if not sections:
        return ""
    return "## Symbolic Context (pre-hydrated from Knowledge Base)\n\n" + "\n\n".join(sections)


class KbHydrationCapability(AbstractCapability[Any]):
    """Ring 1 capability that pushes pre-hydrated KB symbolic context on request 0 of ``work``."""

    def __init__(
        self,
        knowledge: Knowledge | KnowledgeService,
        *,
        include_ontology_summary: bool = False,
        readable_types: Iterable[str] | None = None,
    ) -> None:
        self._knowledge = knowledge.knowledge if isinstance(knowledge, KnowledgeService) else knowledge
        self._include_ontology_summary = include_ontology_summary
        self._readable_types = tuple(readable_types) if readable_types is not None else None

    async def before_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        if request_context.model_request_parameters.output_object is not None:
            return request_context
        if ctx.usage.requests != 0 or not request_context.messages:
            return request_context
        deps = getattr(ctx, "deps", None)
        turn = getattr(deps, "turn", None)
        if not isinstance(turn, dict):
            return request_context

        role_short = _role_short_name(turn)
        task_id = _task_id_from_turn(turn)
        project_id = _project_id_from_turn(turn)
        target_files = _target_files_from_turn(turn)
        want_catalog = role_short in _CATALOG_ROLES or (role_short == "worker" and not target_files and project_id is not None)

        blocks: list[str] = []
        if self._include_ontology_summary:
            ontology = getattr(self._knowledge, "ontology", None)
            if isinstance(ontology, Ontology):
                summary = render_ontology_summary(ontology, self._readable_types)
                if summary:
                    blocks.append(summary)

        hydrated = ""
        if task_id:
            hydrated = await hydrate_task_context(
                self._knowledge,
                task_id,
                target_files=target_files,
                project_id=project_id,
                include_project_catalog=want_catalog,
            )
        elif project_id and want_catalog:
            catalog = await hydrate_project_catalog(self._knowledge, project_id)
            if catalog:
                hydrated = "## Symbolic Context (pre-hydrated from Knowledge Base)\n\n" + catalog

        if hydrated:
            blocks.append(hydrated)
        elif task_id:
            blocks.append(
                "[Knowledge base pre-hydrated: no linked Component, AcceptanceCriterion, PassNote, "
                "or Convention records exist for this task yet — skip KB probing and work directly from workspace files.]"
            )

        if not blocks:
            return request_context

        content = "\n\n".join(blocks)
        messages = list(request_context.messages)
        last = messages[-1]
        if isinstance(last, ModelRequest):
            messages[-1] = replace(last, parts=[*last.parts, UserPromptPart(content=content)])
        else:
            messages.append(ModelRequest(parts=[UserPromptPart(content=content)]))
        return replace(request_context, messages=messages)


_KINDLING_KB_DESCRIPTIONS: dict[str, str] = {
    **_KB_DEFAULT_DESCRIPTIONS,
    "types": "List readable KB entity types, properties, and relationships (only needed if the schema table is absent).",
    "find": (
        "List entities of one type using optional PostgREST property filters in `query` "
        '(e.g. {"status": "eq.open"}, {"kind": "eq.pitfall"}, {"order": "name.asc"}). '
        "To fetch a single entity by id, prefer `knowledge_get(type, id)`. "
        "Optional top-level `limit` caps the number of returned entities."
    ),
}


class KindlingKnowledgeTools(KnowledgeTools):
    """Ergonomic ``KnowledgeTools`` subclass fixing common LLM query-syntax friction.

    - Accepts an optional top-level ``limit: int`` on ``find`` (in addition to
      ``query["limit"]``), preventing ``extra_forbidden`` tool validation errors.
    - Translates single-entity ``query={"id": "eq.<id>"}`` (or ``{"id": "<id>"}``)
      calls into ``get(type, id)`` (returning ``[entity]`` or ``[]``) instead of
      failing with ``'id' is not a property of '<Type>'``.
    """

    def __init__(
        self,
        service: KnowledgeService,
        *,
        prefix: str = "knowledge_",
        descriptions: Mapping[str, str] | None = None,
        limit: int = 20,
    ) -> None:
        merged = {**_KINDLING_KB_DESCRIPTIONS, **(descriptions or {})}
        super().__init__(service, prefix=prefix, descriptions=merged, limit=limit)

    async def find(
        self,
        ctx: RunContext[Any],
        type: str,
        query: dict[str, str] | None = None,
        limit: int | None = None,
    ) -> list[dict[str, Any]]:
        """
        Args:
            type: Entity type name from the KB schema (e.g. ``Task``, ``Component``, ``Convention``).
            query: Optional PostgREST property filters (never filter on ``id``; use ``knowledge_get``).
            limit: Optional maximum number of entities to return.
        """
        return await self.run_read(self._find_ergonomic(ctx, type, query, limit))

    async def _find_ergonomic(
        self,
        ctx: RunContext[Any],
        type: str,
        query: dict[str, str] | None,
        limit: int | None,
    ) -> list[dict[str, Any]]:
        q = dict(query or {})
        if limit is not None and "limit" not in q:
            q["limit"] = str(limit)
        raw_id = q.get("id")
        non_meta_keys = {k for k in q if k not in {"limit", "offset", "order", "select"}}
        if isinstance(raw_id, str) and non_meta_keys == {"id"}:
            other_ops = ("neq.", "gt.", "gte.", "lt.", "lte.", "like.", "ilike.", "in.", "is.")
            if raw_id.startswith("eq."):
                target_id = raw_id[3:]
            elif not raw_id.startswith(other_ops):
                target_id = raw_id
            else:
                target_id = ""
            if target_id:
                try:
                    entity = await (await self.scoped_knowledge(ctx)).get(type, target_id)
                    return [entity.model_dump()]
                except NotFoundError:
                    return []
        return await self._find(ctx, type, q)


class KindlingKnowledgeToolsPlugin(KnowledgeToolsPlugin):
    """Firebox plugin exposing ``KindlingKnowledgeTools`` to configured roles."""

    def tools(self, service: KnowledgeService) -> KnowledgeTools:
        return KindlingKnowledgeTools(
            service,
            prefix=self.config.prefix,
            descriptions=self.config.descriptions,
            limit=self.config.limit,
        )
