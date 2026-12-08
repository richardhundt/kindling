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

from dataclasses import replace
from typing import Any

from pydantic_ai import RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext
from tinderbox.knowledge import Entity, Knowledge, Ref
from tinderbox.service import KnowledgeService

from kindling.workspace import parse_pass_id


def _task_id_from_turn(turn: dict[str, Any]) -> str | None:
    record = turn.get("record") or {}
    for cell in record.get("cells") or []:
        values = cell.get("values") or {}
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


async def _safe_neighbours(knowledge: Knowledge, ref: Ref, rel: str, *, incoming: bool = False) -> list[Entity]:
    try:
        return await knowledge.neighbours(ref, rel, incoming=incoming)
    except Exception:
        return []


async def hydrate_task_context(knowledge: Knowledge | KnowledgeService, task_id: str) -> str:
    """Query the KB graph for ``task_id`` and format a compact symbolic briefing.

    Returns an empty string if no criteria, pass notes, components, or
    conventions exist for ``task_id``.
    """
    if isinstance(knowledge, KnowledgeService):
        knowledge = knowledge.knowledge
    task_ref = Ref(type="Task", id=task_id)
    sections: list[str] = []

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

    # 2. Prior Pass Notes & Dead Ends (note_of -> Task)
    notes = await _safe_neighbours(knowledge, task_ref, "note_of", incoming=True)
    if notes:
        lines = ["### Prior Pass Notes & Dead Ends (do not repeat failed approaches)"]
        for n in sorted(notes, key=lambda e: (int(e.properties.get("attempt") or 0), e.id)):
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

    # 3. Linked Components, Test Commands, Invariants, Docs & Conventions
    components = await _safe_neighbours(knowledge, task_ref, "about", incoming=False)
    conventions: list[Entity] = []
    if components:
        lines = ["### Linked Component(s)"]
        for comp in sorted(components, key=lambda e: e.id):
            p = comp.properties
            name = p.get("name") or comp.id
            summary = p.get("summary") or ""
            lines.append(f"- `{comp.id}` ({name})" + (f": {summary}" if summary else ""))
            if p.get("code"):
                lines.append(f"  - Code: {p['code']}")
            if p.get("test_cmd"):
                lines.append(f"  - Fast test command: `{p['test_cmd']}`")
            if p.get("invariants"):
                lines.append(f"  - Invariants: {p['invariants']}")
            docs = await _safe_neighbours(knowledge, Ref(type="Component", id=comp.id), "describes", incoming=True)
            if docs:
                doc_paths = ", ".join(f"`{d.properties.get('path') or d.id}`" for d in sorted(docs, key=lambda e: e.id))
                lines.append(f"  - Docs: {doc_paths}")
            conventions.extend(await _safe_neighbours(knowledge, Ref(type="Component", id=comp.id), "applies_to", incoming=True))
        sections.append("\n".join(lines))

    # 4. Project-level Conventions / Pitfalls
    projects = await _safe_neighbours(knowledge, task_ref, "of_project", incoming=False)
    for proj in projects:
        conventions.extend(await _safe_neighbours(knowledge, Ref(type="Project", id=proj.id), "applies_to_project", incoming=True))

    if conventions:
        seen: set[str] = set()
        lines = ["### Conventions, Invariants & Known Pitfalls"]
        for conv in sorted(conventions, key=lambda e: e.id):
            if conv.id in seen:
                continue
            seen.add(conv.id)
            p = conv.properties
            kind = p.get("kind") or "convention"
            lines.append(f"- [{kind}] `{conv.id}`: {p.get('summary', '')}")
        sections.append("\n".join(lines))

    if not sections:
        return ""
    return "## Symbolic Context (pre-hydrated from Knowledge Base)\n\n" + "\n\n".join(sections)


class KbHydrationCapability(AbstractCapability[Any]):
    """Ring 1 capability that pushes pre-hydrated KB symbolic context on request 0 of ``work``."""

    def __init__(self, knowledge: Knowledge | KnowledgeService) -> None:
        self._knowledge = knowledge.knowledge if isinstance(knowledge, KnowledgeService) else knowledge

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
        task_id = _task_id_from_turn(turn)
        if not task_id:
            return request_context

        hydrated = await hydrate_task_context(self._knowledge, task_id)
        if not hydrated:
            hydrated = (
                "[Knowledge base pre-hydrated: no linked Component, AcceptanceCriterion, PassNote, "
                "or Convention records exist for this task yet — skip KB probing and work directly from workspace files.]"
            )

        messages = list(request_context.messages)
        last = messages[-1]
        if isinstance(last, ModelRequest):
            messages[-1] = replace(last, parts=[*last.parts, UserPromptPart(content=hydrated)])
        else:
            messages.append(ModelRequest(parts=[UserPromptPart(content=hydrated)]))
        return replace(request_context, messages=messages)
