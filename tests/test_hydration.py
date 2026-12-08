"""Unit tests for deterministic neuro-symbolic KB pre-hydration (``kindling.hydration``)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from pydantic_ai.messages import ModelRequest, UserPromptPart
from pydantic_ai.models import ModelRequestContext, ModelRequestParameters
from pydantic_ai.usage import RunUsage
from tinderbox.knowledge import Ontology, Ref
from tinderbox.service import KnowledgeService

from kindling.hydration import KbHydrationCapability, hydrate_task_context

ONTOLOGY_PATH = Path(__file__).resolve().parent.parent / "ontology.yml"


def _ontology() -> Ontology:
    return Ontology.model_validate(yaml.safe_load(ONTOLOGY_PATH.read_text(encoding="utf-8")))


def _turn_ctx(task_id: str) -> Any:
    return SimpleNamespace(
        usage=RunUsage(requests=0),
        deps=SimpleNamespace(turn={"record": {"cells": [{"values": {"taskId": task_id}}]}}),
    )


def _req_ctx(*, structured: bool = False) -> ModelRequestContext:
    return ModelRequestContext(
        model=SimpleNamespace(),  # type: ignore[arg-type]
        messages=[ModelRequest(parts=[UserPromptPart(content="Work now")])],
        model_settings=None,
        model_request_parameters=ModelRequestParameters(output_object=SimpleNamespace() if structured else None),
    )


@pytest.mark.asyncio
async def test_hydrate_task_context_pushes_criteria_pass_notes_component_and_conventions(tmp_path: Path) -> None:
    with KnowledgeService.create(tmp_path / "kb", _ontology()) as svc:
        kb = svc.knowledge
        await kb.put("Project", {"project_id": "fb", "name": "Firebox"})
        await kb.put(
            "Component",
            {
                "component_id": "fb:kernel",
                "name": "Kernel",
                "summary": "Plugin lifecycle and apply()",
                "code": ["src/firebox/kernel.py"],
                "test_cmd": "pytest -q tests/test_changes.py",
                "invariants": ["KERNEL-38", "KERNEL-39"],
            },
        )
        await kb.put("Document", {"document_id": "doc:kernel", "path": "docs/kernel.md", "title": "Kernel"})
        await kb.put(
            "Convention",
            {
                "convention_id": "conv:top-level-ids",
                "kind": "pitfall",
                "summary": "Applied.replaced reports top-level group IDs, never slash-qualified child IDs.",
                "source": "review",
            },
        )
        await kb.put(
            "Convention",
            {
                "convention_id": "conv:no-pydantic-in-core",
                "kind": "convention",
                "summary": "Keep public docs synced with rule tables.",
            },
        )
        await kb.put("Task", {"task_id": "T-42", "title": "Nested apply", "brief": "Detect nested changes"})
        await kb.put(
            "AcceptanceCriterion",
            {
                "criterion_id": "T-42.c1",
                "kind": "test",
                "statement": "Nested include change triggers replacement",
                "check_cmd": "pytest -q tests/test_changes.py",
                "status": "pending",
            },
        )
        await kb.put(
            "AcceptanceCriterion",
            {
                "criterion_id": "T-42.c2",
                "kind": "rubric",
                "statement": "docs/kernel.md limitations section updated",
                "status": "passed",
                "evidence": "Updated line 532",
            },
        )
        await kb.put(
            "PassNote",
            {
                "pass_id": "T-42.p1",
                "attempt": 1,
                "commit": "abcdef123456",
                "completed": "Updated docs/kernel.md",
                "remaining": "Wire recursive diff in Group.apply",
                "dead_ends": "Returning 'included/a' failed test_kernel_38 (expects parent 'included').",
            },
        )

        await kb.link(Ref(type="Task", id="T-42"), "of_project", Ref(type="Project", id="fb"))
        await kb.link(Ref(type="Task", id="T-42"), "about", Ref(type="Component", id="fb:kernel"))
        await kb.link(Ref(type="Document", id="doc:kernel"), "describes", Ref(type="Component", id="fb:kernel"))
        await kb.link(Ref(type="Convention", id="conv:top-level-ids"), "applies_to", Ref(type="Component", id="fb:kernel"))
        await kb.link(Ref(type="Convention", id="conv:no-pydantic-in-core"), "applies_to_project", Ref(type="Project", id="fb"))
        await kb.link(Ref(type="AcceptanceCriterion", id="T-42.c1"), "criterion_of", Ref(type="Task", id="T-42"))
        await kb.link(Ref(type="AcceptanceCriterion", id="T-42.c2"), "criterion_of", Ref(type="Task", id="T-42"))
        await kb.link(Ref(type="PassNote", id="T-42.p1"), "note_of", Ref(type="Task", id="T-42"))

        text = await hydrate_task_context(kb, "T-42")
        assert "### Acceptance Criteria" in text
        assert "[pending] `T-42.c1` (test): Nested include change triggers replacement" in text
        assert "[passed] `T-42.c2` (rubric)" in text
        assert "### Prior Pass Notes & Dead Ends" in text
        assert "Returning 'included/a' failed test_kernel_38" in text
        assert "Fast test command: `pytest -q tests/test_changes.py`" in text
        assert "Applied.replaced reports top-level group IDs" in text
        assert "Keep public docs synced" in text

        # Capability injects into request 0 of `work` and skips `decide` and later requests.
        cap = KbHydrationCapability(svc)
        out = await cap.before_model_request(_turn_ctx("T-42"), _req_ctx())
        parts = [p.content for p in out.messages[-1].parts if isinstance(p, UserPromptPart)]
        assert any("Symbolic Context" in p for p in parts)

        decide = await cap.before_model_request(_turn_ctx("T-42"), _req_ctx(structured=True))
        assert len(decide.messages[-1].parts) == 1

        # Empty task gets explicit 1-line "skip KB probing" notice so it wastes 0 KB tool calls.
        await kb.put("Task", {"task_id": "T-EMPTY", "title": "Empty", "brief": "Plain"})
        empty_out = await cap.before_model_request(_turn_ctx("T-EMPTY"), _req_ctx())
        empty_parts = [p.content for p in empty_out.messages[-1].parts if isinstance(p, UserPromptPart)]
        assert any("skip KB probing" in p for p in empty_parts)
