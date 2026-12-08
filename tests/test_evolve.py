"""Unit tests for Meta-Harness outer-loop evolution (``kindling.eval.evolve``)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelMessage, ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from kindling.eval.evolve import (
    ArchiveEntry,
    best_baseline,
    check_ring_boundary,
    is_allowed_ring_path,
    is_pareto_improvement,
    load_archive,
    propose_harness_patch,
)


def _init_mini_kindling(repo: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    (repo / "prompts" / "worker").mkdir(parents=True)
    (repo / "prompts" / "worker" / "work.jinja").write_text("Work now.\n", encoding="utf-8")
    (repo / "harness" / "skills").mkdir(parents=True)
    (repo / "src" / "kindling").mkdir(parents=True)
    (repo / "src" / "kindling" / "workshop.py").write_text("# ring 0\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)


def test_ring_0_immutability_boundary() -> None:
    # Mutable Ring 1-2 paths are allowed.
    assert is_allowed_ring_path("prompts/worker/work.jinja")
    assert is_allowed_ring_path("harness/skills/pytest-fast/SKILL.md")
    assert is_allowed_ring_path("harness/capabilities.py")
    assert is_allowed_ring_path("src/kindling/shell.py")
    assert is_allowed_ring_path("src/kindling/capabilities.py")
    assert is_allowed_ring_path("src/kindling/actors.py")
    assert is_allowed_ring_path("src/kindling/skills.py")

    # Ring 0 paths (charter, workshop, sandbox, eval runner, corpus, traversal) are refused.
    disallowed = [
        "protocols/work.charter",
        "src/kindling/workshop.py",
        "src/kindling/sandbox.py",
        "src/kindling/eval/runner.py",
        "evals/corpus.yml",
        "prompts/../../src/kindling/workshop.py",
    ]
    assert check_ring_boundary(["prompts/worker/work.jinja", *disallowed]) == disallowed


def test_archive_loading_and_pareto_frontier(tmp_path: Path) -> None:
    evals = tmp_path / "evals"
    for name, passed, total, tok_in, tok_out, fric, status in [
        ("iter-000", 0, 2, 450000, 4000, 7, "baseline"),
        ("iter-001", 1, 2, 550000, 14000, 2, "candidate"),
    ]:
        d = evals / name
        d.mkdir(parents=True)
        (d / "scores.json").write_text(
            json.dumps(
                {
                    "split": "train",
                    "passed": passed,
                    "total": total,
                    "pass_rate": passed / total,
                    "avg_tokens_in": tok_in,
                    "avg_tokens_out": tok_out,
                    "tasks": [],
                }
            ),
            encoding="utf-8",
        )
        (d / "diagnostics.json").write_text(
            json.dumps({"overall": {"avg_duration_s": 300.0, "friction": {"tool_errors": fric}}}),
            encoding="utf-8",
        )
        (d / "manifest.json").write_text(json.dumps({"status": status}), encoding="utf-8")

    entries = load_archive(evals)
    assert [e.name for e in entries] == ["iter-000", "iter-001"]
    base = best_baseline(entries, split="train")
    assert base is not None and base.name == "iter-001"

    # Higher pass_rate wins.
    better_pass = ArchiveEntry("iter-002", evals / "iter-002", "train", 2, 2, 1.0, 600000, 20000, 400.0, 3, 3, 0, 0, 0, "evaluating", "", True, {})
    ok, reason = is_pareto_improvement(better_pass, base)
    assert ok and "pass_rate improved" in reason

    # Same pass_rate + lower friction wins.
    lower_fric = ArchiveEntry("iter-002", evals / "iter-002", "train", 1, 2, 0.5, 550000, 14000, 300.0, 0, 0, 0, 0, 0, "evaluating", "", True, {})
    ok, reason = is_pareto_improvement(lower_fric, base)
    assert ok and "lower friction" in reason

    # Same pass_rate + same friction + >=10% lower output tokens wins.
    leaner = ArchiveEntry("iter-002", evals / "iter-002", "train", 1, 2, 0.5, 550000, 11000, 300.0, 2, 2, 0, 0, 0, "evaluating", "", True, {})
    ok, reason = is_pareto_improvement(leaner, base)
    assert ok and "output tokens" in reason

    # Regressed pass_rate is rejected.
    worse = ArchiveEntry("iter-002", evals / "iter-002", "train", 0, 2, 0.0, 100000, 1000, 50.0, 0, 0, 0, 0, 0, "evaluating", "", True, {})
    ok, reason = is_pareto_improvement(worse, base)
    assert not ok and "regressed" in reason


def test_best_baseline_matches_overlapping_task_subset(tmp_path: Path) -> None:
    evals = tmp_path / "evals"
    # iter-006 ran only 2 easy tasks (100%); iter-007 ran 3 tasks (1/3 = 33.3%).
    for name, tasks in [
        ("iter-006", [{"task_id": "t1", "passed": True, "tokens_in": 100, "tokens_out": 20}, {"task_id": "t2", "passed": True, "tokens_in": 100, "tokens_out": 20}]),
        ("iter-007", [{"task_id": "t1", "passed": True, "tokens_in": 200, "tokens_out": 40}, {"task_id": "t2", "passed": False, "tokens_in": 200, "tokens_out": 40}, {"task_id": "t3", "passed": False, "tokens_in": 200, "tokens_out": 40}]),
    ]:
        d = evals / name
        d.mkdir(parents=True)
        passed = sum(1 for t in tasks if t["passed"])
        (d / "scores.json").write_text(
            json.dumps({"split": "train", "passed": passed, "total": len(tasks), "pass_rate": passed / len(tasks), "avg_tokens_in": 150, "avg_tokens_out": 30, "tasks": tasks}),
            encoding="utf-8",
        )
    entries = load_archive(evals)
    # Comparing a 3-task run (t1, t2, t3) must select iter-007 (the only run covering all 3), not iter-006!
    base = best_baseline(entries, split="train", task_ids=["t1", "t2", "t3"])
    assert base is not None and base.name == "iter-007" and base.total == 3 and base.passed == 1


@pytest.mark.asyncio
async def test_proposer_writes_ring2_skill_and_blocks_ring0(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_mini_kindling(repo)
    evals = tmp_path / "evals"
    (evals / "iter-000").mkdir(parents=True)
    (evals / "iter-000" / "scores.json").write_text(
        json.dumps({"split": "train", "passed": 0, "total": 1, "pass_rate": 0.0, "avg_tokens_in": 1000, "avg_tokens_out": 200, "tasks": []}),
        encoding="utf-8",
    )

    step = 0

    def scripted_proposer(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        nonlocal step
        step += 1
        if step == 1:
            return ModelResponse(parts=[ToolCallPart(tool_name="list_iterations", args={}, tool_call_id="p1")])
        if step == 2:
            # Attempt a Ring 0 write first — must be refused by the toolset!
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="write_repo_file",
                        args={"path": "src/kindling/workshop.py", "text": "hacked"},
                        tool_call_id="p2",
                    )
                ]
            )
        if step == 3:
            # Write a legitimate Ring 2 procedural skill.
            return ModelResponse(
                parts=[
                    ToolCallPart(
                        tool_name="write_repo_file",
                        args={
                            "path": "harness/skills/run-tests-early/SKILL.md",
                            "text": "---\nname: run-tests-early\ndescription: Run pytest right after first edit.\n---\nRun pytest.\n",
                        },
                        tool_call_id="p3",
                    )
                ]
            )
        if step == 4:
            return ModelResponse(parts=[ToolCallPart(tool_name="check_candidate", args={}, tool_call_id="p4")])
        return ModelResponse(parts=[TextPart(content="Added run-tests-early skill so workers verify edits immediately.")])

    hypothesis, changed, patch_text = await propose_harness_patch(
        root=repo,
        evals_dir=evals,
        worktree=repo,
        model=FunctionModel(scripted_proposer),
        request_limit=8,
    )
    assert "run-tests-early" in hypothesis
    assert changed == ["harness/skills/run-tests-early/SKILL.md"]
    assert "run-tests-early" in patch_text
    assert (repo / "src" / "kindling" / "workshop.py").read_text(encoding="utf-8") == "# ring 0\n"
