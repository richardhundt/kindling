"""Tests for ``kindling.skills`` (``SkillCatalog`` and ``SkillsPlugin``)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from firebox import Entry, Kernel, plugins

from tinderbox.runtime import Toolsets, compile_protocol

from kindling.skills import InvalidSkillError, SkillCatalog, parse_skill

MINI_CHARTER = """
protocol Work {
  roles { lead: Agent; worker: Agent; reviewer: Agent; }
  bindings {
    taskId: String @key;
    note: String;
  }
  messages {
    lead -> worker.Assign { out taskId; }
    worker -> reviewer.Patch { in taskId; out note; }
  }
}
"""


def _write_skill(root: Path, folder: str, frontmatter: str, body: str) -> Path:
    path = root / folder / "SKILL.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\n{frontmatter.strip()}\n---\n\n{body.strip()}\n", encoding="utf-8")
    return path


def test_skill_catalog_loads_filters_and_fingerprints(tmp_path: Path) -> None:
    """SkillCatalog loads valid SKILL.md files, filters by role, and changes fingerprint on any edit."""
    skills_dir = tmp_path / "skills"
    assert SkillCatalog.load(skills_dir).for_role("Work/worker") == []

    _write_skill(
        skills_dir,
        "pytest-triage",
        "name: pytest-triage\ndescription: Run targeted pytest first.\nroles: [Work/worker]\ntags: [python, testing]",
        "# Pytest Triage\nAlways run the targeted test file first.",
    )
    _write_skill(
        skills_dir,
        "shared-style",
        "name: shared-style\ndescription: Repository coding conventions.",
        "# Shared Style\nKeep diffs minimal.",
    )

    catalog = SkillCatalog.load(skills_dir)
    assert [s.name for s in catalog.for_role("Work/worker")] == ["pytest-triage", "shared-style"]
    assert [s.name for s in catalog.for_role("Work/reviewer")] == ["shared-style"]
    assert catalog.get("pytest-triage", role="Work/reviewer") is None
    assert catalog.get("pytest-triage", role="Work/worker") is not None

    fp_worker_before = catalog.fingerprint("Work/worker")
    fp_reviewer_before = catalog.fingerprint("Work/reviewer")
    assert fp_worker_before.startswith("skills:sha256:")
    assert fp_worker_before != fp_reviewer_before

    # Modifying a worker-only skill changes the worker fingerprint without changing reviewer's.
    _write_skill(
        skills_dir,
        "pytest-triage",
        "name: pytest-triage\ndescription: Run targeted pytest first.\nroles: [Work/worker]\ntags: [python, testing]",
        "# Pytest Triage\nRun pytest -q on the targeted test module first.",
    )
    updated = SkillCatalog.load(skills_dir)
    assert updated.fingerprint("Work/worker") != fp_worker_before
    assert updated.fingerprint("Work/reviewer") == fp_reviewer_before


def test_invalid_and_duplicate_skills_raise_loudly(tmp_path: Path) -> None:
    """Malformed frontmatter, missing required fields, or duplicate skill names raise InvalidSkillError."""
    bad = tmp_path / "no-frontmatter" / "SKILL.md"
    bad.parent.mkdir(parents=True)
    bad.write_text("# Just markdown\n", encoding="utf-8")
    with pytest.raises(InvalidSkillError, match="missing YAML frontmatter"):
        parse_skill(bad)

    missing_desc = _write_skill(tmp_path / "bad2", "a", "name: only-name", "body")
    with pytest.raises(InvalidSkillError, match="'description'"):
        parse_skill(missing_desc)

    dup_dir = tmp_path / "dups"
    _write_skill(dup_dir, "one", "name: same\ndescription: first", "body 1")
    _write_skill(dup_dir, "two", "name: same\ndescription: second", "body 2")
    with pytest.raises(InvalidSkillError, match="duplicate skill name 'same'"):
        SkillCatalog.load(dup_dir)


async def test_skills_plugin_mounts_offers_toolsets_and_executes_tools(tmp_path: Path) -> None:
    """SkillsPlugin mounts into Firebox, offers per-role FunctionToolsets, and serves skills_list/skills_read."""
    proto_path = tmp_path / "work.protocol.json"
    proto_path.write_text(json.dumps(compile_protocol(MINI_CHARTER)), encoding="utf-8")
    skills_dir = tmp_path / "harness" / "skills"
    _write_skill(
        skills_dir,
        "edit-carefully",
        "name: edit-carefully\ndescription: Verify diffs before patching.\nroles: [Work/worker]\ntags: [git]",
        "Always check git diff before submitting Patch.",
    )
    _write_skill(
        skills_dir,
        "review-checklist",
        "name: review-checklist\ndescription: Review criteria.\nroles: [Work/reviewer]",
        "Check edge cases and test coverage.",
    )

    entries = [
        Entry(id="log", name="sqlite-log", config={"file": "work.log"}),
        Entry(id="state", name="memory-state"),
        Entry(id="runtime", name="runtime", config={"protocols": ["work.protocol.json"]}),
        Entry(
            id="skills",
            name="kindling.skills:SkillsPlugin",
            config={"directory": "harness/skills", "roles": ["Work/worker", "Work/reviewer"]},
        ),
    ]

    async with Kernel(plugins(entries), root=tmp_path) as kernel:
        toolsets = kernel.get(Toolsets)
        catalog = kernel.get(SkillCatalog)
        [worker_ts] = toolsets.of("Work/worker")
        [reviewer_ts] = toolsets.of("Work/reviewer")

        # Exercise the actual FunctionToolset tool callables directly (no mocks).
        worker_list = worker_ts.tools["skills_list"].function()
        worker_read = worker_ts.tools["skills_read"].function
        assert worker_list == [{"name": "edit-carefully", "description": "Verify diffs before patching.", "tags": ["git"]}]
        assert worker_read("edit-carefully") == "Always check git diff before submitting Patch."
        assert "unknown skill 'review-checklist'" in worker_read("review-checklist")

        reviewer_list = reviewer_ts.tools["skills_list"].function()
        assert [item["name"] for item in reviewer_list] == ["review-checklist"]
        assert catalog.fingerprint("Work/worker") != catalog.fingerprint("Work/reviewer")
