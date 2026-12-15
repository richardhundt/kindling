"""Unit tests for pre-hydrated procedural skill injection, Delta-Spec slots,
disjoint ``targetFiles`` validation, and post-merge bi-temporal KG projection."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
import yaml
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from tinderbox.knowledge import Grounding, Join, Ontology, Put, Ref
from tinderbox.service import KnowledgeService

from kindling.delta import (
    DeltaSpec,
    check_disjoint_target_files,
    parse_delta_from_mapping,
    parse_delta_from_text,
    project_delta_to_kb,
)
from kindling.hydration import hydrate_task_context
from kindling.skills import SkillCatalog, SkillHydrationCapability
from kindling.workshop import _parse_delegations

ROOT = Path(__file__).resolve().parents[1]


def _load_ontology() -> Ontology:
    return Ontology.model_validate(yaml.safe_load((ROOT / "ontology.yml").read_text(encoding="utf-8")))


# -- 1. Pre-hydrated procedural skill injection ----------------------------------------


@pytest.mark.asyncio
async def test_skill_hydration_pushes_always_skills_prompt_and_simulated_modes() -> None:
    catalog = SkillCatalog.load(ROOT / "harness" / "skills")
    # Reflector skills & review-patch are all registered with `when: [always]` in harness/skills/
    assert [s.name for s in catalog.pushed_for("Reflector/foreman")] == ["reflect-medallion"]
    assert [s.name for s in catalog.pushed_for("Reflector/ungated")] == ["reflect-ungated"]
    assert [s.name for s in catalog.pushed_for("Work/reviewer")] == ["review-patch"]
    assert catalog.pull_for("Work/reviewer") == []

    # Mode A (default prompt hydration): skill body arrives on request 0 with zero tool calls
    seen_prompt_parts: list[str] = []

    def _capture_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, UserPromptPart) and isinstance(part.content, str):
                        seen_prompt_parts.append(part.content)
        return ModelResponse(parts=[TextPart(content="done")])

    agent_prompt = Agent(
        FunctionModel(_capture_model),
        capabilities=[SkillHydrationCapability(catalog, "Work/reviewer")],
    )
    await agent_prompt.run("Audit commit abc123")
    joined = "\n".join(seen_prompt_parts)
    assert "## Pre-Hydrated Procedural Skill(s)" in joined
    assert "### Skill: `review-patch`" in joined
    assert "Executable Adversarial Breaker" in joined

    # Mode B (simulated_tool=True): injects synthetic skills_read ToolCallPart + ToolReturnPart
    seen_tool_returns: list[ToolReturnPart] = []

    def _capture_sim_model(messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        for msg in messages:
            if isinstance(msg, ModelRequest):
                for part in msg.parts:
                    if isinstance(part, ToolReturnPart):
                        seen_tool_returns.append(part)
        return ModelResponse(parts=[TextPart(content="done")])

    agent_sim = Agent(
        FunctionModel(_capture_sim_model),
        capabilities=[SkillHydrationCapability(catalog, "Work/reviewer", simulated_tool=True)],
    )
    await agent_sim.run("Audit commit abc123")
    assert len(seen_tool_returns) == 1
    assert seen_tool_returns[0].tool_name == "skills_read"
    assert "Executable Adversarial Breaker" in str(seen_tool_returns[0].content)


# -- 2. Delta-Spec parsing & disjoint targetFiles validation ---------------------------


def test_delta_spec_parsing_formatting_and_disjoint_target_files() -> None:
    raw_json = """
    [
      {
        "mode": "builder",
        "title": "Schema editor fix",
        "brief": "Update sqlite schema editor",
        "targetFiles": ["django/db/backends/sqlite3/schema.py"],
        "added": ["Disambiguate single-field unique_together constraints"],
        "unchanged": ["Preserve existing unique=True column constraints"],
        "verifyCmd": "python tests/runtests.py migrations.test_operations"
      },
      {
        "mode": "builder",
        "title": "Postgres schema editor fix",
        "brief": "Update postgresql schema editor",
        "targetFiles": ["django/db/backends/postgresql/schema.py"],
        "modified": ["_delete_composed_index -> filter primary_key=False"]
      },
      {
        "mode": "scout",
        "title": "Check sqlite tests",
        "brief": "Locate tests touching _delete_composed_index",
        "targetFiles": ["django/db/backends/sqlite3/schema.py"]
      }
    ]
    """
    items = _parse_delegations(raw_json)
    assert len(items) == 3
    assert "### Delta Contract" in items[0]["delta_section"]
    assert "**ADDED:**" in items[0]["delta_section"]
    assert "**UNCHANGED (do not break):**" in items[0]["delta_section"]
    assert "**Verify:** `python tests/runtests.py migrations.test_operations`" in items[0]["delta_section"]

    # Sibling builders are disjoint; read-only scout overlapping builder path is allowed!
    assert check_disjoint_target_files(items) == []

    # Exact collision between two builders -> flagged
    exact_overlap = [
        {"mode": "builder", "title": "B1", "targetFiles": ["./src/auth.py"]},
        {"mode": "builder", "title": "B2", "targetFiles": ["src/auth.py"]},
    ]
    conflicts = check_disjoint_target_files(exact_overlap)
    assert len(conflicts) == 1
    assert conflicts[0].child_a == "B1" and conflicts[0].child_b == "B2"

    # Directory prefix containment between two builders -> flagged
    dir_overlap = [
        {"mode": "builder", "title": "B1", "targetFiles": ["src/db/"]},
        {"mode": "builder", "title": "B2", "targetFiles": ["src/db/schema.py"]},
    ]
    conflicts_dir = check_disjoint_target_files(dir_overlap)
    assert len(conflicts_dir) == 1

    # Parse Markdown Delta block from Patch summary text
    patch_text = """
    - **Root cause:** Missing kwarg forwarding.
    - **Delta:**
      - ADDED: `BaseConstraint.violation_error_code` forwarded in all subclasses.
      - MODIFIED: `UniqueConstraint.validate` -> uses `self.get_violation_error_code()`
      - REMOVED: id:old_hardcoded_code_rule
      - UNCHANGED: Default error code remains `'unique_together'`.
      - SUPERSEDES: old_constraint_conv
      - VERIFY: `pytest tests/constraints/`
    """
    parsed = parse_delta_from_text(patch_text)
    assert parsed.slot_count() == 5
    assert len(parsed.added) == 1
    assert len(parsed.modified) == 1
    assert parsed.removed == ["id:old_hardcoded_code_rule"]
    assert parsed.unchanged == ["Default error code remains `'unique_together'`."]
    assert parsed.supersedes == ["old_constraint_conv"]
    assert parsed.verify_cmd == "pytest tests/constraints/"

    # Mapping parser supports nested `delta` dict as well
    nested = parse_delta_from_mapping({"target_files": ["a.py"], "delta": {"added": ["foo"], "unchanged": ["bar"]}})
    assert nested.target_files == ["a.py"]
    assert nested.added == ["foo"]
    assert nested.unchanged == ["bar"]


# -- 3. Post-merge bi-temporal KG projection & Gold immunity ---------------------------


@pytest.mark.asyncio
async def test_post_merge_delta_projection_supersedes_revokes_and_protects_gold(tmp_path: Path) -> None:
    ontology = _load_ontology()
    with KnowledgeService.create(tmp_path / "kb", ontology) as svc:
        kb = svc.knowledge
        await kb.apply(
            [
                Put(type="Project", properties={"project_id": "demo", "name": "Demo", "task_seq": 5}),
                Put(
                    type="Component",
                    properties={"component_id": "demo:auth", "name": "Auth", "task_seq": 5},
                    tier="gold",
                    authored_by="operator",
                ),
                Join(source=Ref(type="Component", id="demo:auth"), type="part_of", target=Ref(type="Project", id="demo")),
                Put(type="Task", properties={"task_id": "T-42", "title": "Migrate auth envelope", "outcome": "done"}),
                Join(source=Ref(type="Task", id="T-42"), type="of_project", target=Ref(type="Project", id="demo")),
                Join(source=Ref(type="Task", id="T-42"), type="about", target=Ref(type="Component", id="demo:auth")),
                # Existing active Silver convention to be superseded
                Put(
                    type="Convention",
                    properties={"convention_id": "auth_v1_dict", "kind": "convention", "summary": "Return raw dict from auth helpers."},
                    tier="silver",
                    authored_by="promoter",
                    grounding=Grounding(scheme="manual", summary="era 1"),
                ),
                Join(source=Ref(type="Convention", id="auth_v1_dict"), type="applies_to", target=Ref(type="Component", id="demo:auth")),
                # Existing active Silver convention to be causally revoked via REMOVED
                Put(
                    type="Convention",
                    properties={"convention_id": "legacy_token_header", "kind": "convention", "summary": "Accept X-Legacy-Token header."},
                    tier="silver",
                    authored_by="promoter",
                    grounding=Grounding(scheme="manual", summary="era 1"),
                ),
                Join(source=Ref(type="Convention", id="legacy_token_header"), type="applies_to", target=Ref(type="Component", id="demo:auth")),
                # Gold constitutional canon that MUST NEVER be revoked autonomously
                Put(
                    type="Convention",
                    properties={"convention_id": "gold_never_log_secrets", "kind": "invariant", "summary": "Never log bearer tokens or raw secrets."},
                    tier="gold",
                    authored_by="operator",
                ),
                Join(source=Ref(type="Convention", id="gold_never_log_secrets"), type="applies_to", target=Ref(type="Component", id="demo:auth")),
            ]
        )

        delta = DeltaSpec(
            added=["Require trace_id on all auth audit events."],
            modified=["Auth helpers return Result.success / Result.fail instead of raw dicts."],
            removed=["Drop legacy header support (id:legacy_token_header)."],
            supersedes=["auth_v1_dict", "gold_never_log_secrets"],
        )
        proj = await project_delta_to_kb(
            svc,
            task_id="T-42",
            commit="abcdef1234567890",
            delta=delta,
            project_id="demo",
            component_ids=("demo:auth",),
        )

        assert len(proj.added_ids) == 1
        assert len(proj.modified_ids) == 1
        assert proj.superseded_ids == ("auth_v1_dict",)
        assert proj.revoked_ids == ("legacy_token_header",)
        assert proj.skipped_gold_ids == ("gold_never_log_secrets",)

        # Verify bi-temporal statuses in KB
        v_sup = await kb.at("Convention", "auth_v1_dict")
        assert v_sup.status == "superseded"
        v_rev = await kb.at("Convention", "legacy_token_header")
        assert v_rev.status == "revoked"
        v_gold = await kb.at("Convention", "gold_never_log_secrets")
        assert v_gold.status == "active" and v_gold.tier == "gold"

        # Next task hydrated on demo:auth sees the new Silver deltas + Gold canon, and NEVER the superseded/revoked ones!
        await kb.apply(
            [
                Put(type="Task", properties={"task_id": "T-43", "title": "Next auth task"}),
                Join(source=Ref(type="Task", id="T-43"), type="of_project", target=Ref(type="Project", id="demo")),
                Join(source=Ref(type="Task", id="T-43"), type="about", target=Ref(type="Component", id="demo:auth")),
            ]
        )
        hydrated = await hydrate_task_context(kb, "T-43", project_id="demo", role="Work/worker")
        assert "Require trace_id on all auth audit events." in hydrated
        assert "Auth helpers return Result.success / Result.fail" in hydrated
        assert "Never log bearer tokens or raw secrets." in hydrated
        assert "Return raw dict from auth helpers." not in hydrated
        assert "Accept X-Legacy-Token header." not in hydrated
