"""Unit tests for skill-attached verifiers (``kindling.skills`` + ``kindling.verifiers``)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic_ai import ModelRetry
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models import ModelRequestContext, ModelRequestParameters
from pydantic_ai.models.function import AgentInfo, FunctionModel
from pydantic_ai.tools import ToolDefinition
from pydantic_ai.usage import RunUsage, UsageLimits

from kindling.skills import InvalidSkillError, SkillCatalog
from kindling.verifiers import SkillVerifierCapability, format_verifier_results, verify_workspace


def _write_skill(skills_dir: Path, name: str, text: str) -> None:
    folder = skills_dir / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(text, encoding="utf-8")


def _ctx(requests: int, limit: int = 20, run_id: str = "r1") -> Any:
    return SimpleNamespace(
        run_id=run_id,
        usage=RunUsage(requests=requests),
        usage_limits=UsageLimits(request_limit=limit),
    )


def _req_ctx(*, structured: bool = False) -> ModelRequestContext:
    params = ModelRequestParameters(
        function_tools=[
            ToolDefinition(name="shell_read_file"),
            ToolDefinition(name="shell_edit_file"),
            ToolDefinition(name="shell_run"),
        ],
        output_object=SimpleNamespace() if structured else None,
    )
    return ModelRequestContext(
        model=SimpleNamespace(),  # type: ignore[arg-type]
        messages=[ModelRequest(parts=[ToolReturnPart(tool_name="shell_edit_file", content="edited a.py", tool_call_id="c1")])],
        model_settings=None,
        model_request_parameters=params,
    )


def _user_texts(req: ModelRequestContext) -> list[str]:
    return [
        part.content
        for msg in req.messages
        if isinstance(msg, ModelRequest)
        for part in msg.parts
        if isinstance(part, UserPromptPart) and isinstance(part.content, str)
    ]


def test_skill_verifiers_parsing_validation_and_fingerprint(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    _write_skill(
        skills_dir,
        "safe-edit",
        "---\n"
        "name: safe-edit\n"
        "description: Safe edit workflow.\n"
        "roles: [Work/worker]\n"
        "verifiers:\n"
        "  - id: ran-tests\n"
        "    kind: tool_after_edit\n"
        "    tool: shell_run\n"
        "  - id: no-auth\n"
        "    kind: forbid_paths\n"
        "    patterns: ['**/auth/**']\n"
        "---\n"
        "Body.\n",
    )
    cat1 = SkillCatalog.load(skills_dir)
    skill = cat1.get("safe-edit")
    assert skill is not None and len(skill.verifiers) == 2
    fp1 = cat1.fingerprint("Work/worker")

    # Changing a verifier changes the skill catalog fingerprint (and thus harness_hash).
    _write_skill(
        skills_dir,
        "safe-edit",
        "---\n"
        "name: safe-edit\n"
        "description: Safe edit workflow.\n"
        "roles: [Work/worker]\n"
        "verifiers:\n"
        "  - id: ran-tests\n"
        "    kind: tool_after_edit\n"
        "    tool: shell_changes\n"
        "---\n"
        "Body.\n",
    )
    assert SkillCatalog.load(skills_dir).fingerprint("Work/worker") != fp1

    # Invalid verifier kind fails loudly.
    bad_dir = tmp_path / "bad_skills"
    _write_skill(
        bad_dir,
        "broken",
        "---\nname: broken\ndescription: Bad.\nverifiers:\n  - id: x\n    kind: magic\n---\nBody.\n",
    )
    with pytest.raises(InvalidSkillError, match="invalid kind"):
        SkillCatalog.load(bad_dir)


@pytest.mark.asyncio
async def test_skill_verifier_capability_enforces_tool_after_edit(tmp_path: Path) -> None:
    skills_dir = tmp_path / "skills"
    _write_skill(
        skills_dir,
        "implement",
        "---\n"
        "name: implement\n"
        "description: Implement and test.\n"
        "roles: [Work/worker]\n"
        "verifiers:\n"
        "  - id: ran-tests\n"
        "    kind: tool_after_edit\n"
        "    tool: shell_run\n"
        "    message: Run pytest via shell_run before finishing.\n"
        "---\n"
        "Body.\n",
    )
    cap = SkillVerifierCapability(catalog=SkillCatalog.load(skills_dir), role="Work/worker", remind_remaining=6)
    await cap.before_run(_ctx(0))

    # Before any edit, finishing is allowed immediately.
    assert await cap.before_output_validate(_ctx(2), output_context=None, output="Nothing to change.") == "Nothing to change."

    # After an edit, low-budget request gets a crisp verifier reminder once.
    await cap.after_tool_execute(
        _ctx(15),
        call=ToolCallPart(tool_name="shell_edit_file", args={}, tool_call_id="e1"),
        tool_def=ToolDefinition(name="shell_edit_file"),
        args={},
        result="edited app.py",
    )
    reminded = await cap.before_model_request(_ctx(15, limit=20), _req_ctx())
    assert any("implement/ran-tests" in t and "Run pytest" in t for t in _user_texts(reminded))
    # Does not repeat reminder on next step.
    assert _user_texts(await cap.before_model_request(_ctx(16, limit=20), _req_ctx())) == []

    # Trying to finish `work` without calling shell_run raises ModelRetry once.
    with pytest.raises(ModelRetry, match="implement/ran-tests"):
        await cap.before_output_validate(_ctx(16, limit=20), output_context=None, output="Done!")
    # Won't bounce infinitely a second time if model insists.
    assert await cap.before_output_validate(_ctx(17, limit=20), output_context=None, output="Done!") == "Done!"

    # A new edit re-arms the verifier; running shell_run afterwards clears it cleanly.
    await cap.after_tool_execute(
        _ctx(17),
        call=ToolCallPart(tool_name="shell_edit_file", args={}, tool_call_id="e2"),
        tool_def=ToolDefinition(name="shell_edit_file"),
        args={},
        result="edited app.py",
    )
    await cap.after_tool_execute(
        _ctx(18),
        call=ToolCallPart(tool_name="shell_run", args={"command": "pytest -q"}, tool_call_id="r1"),
        tool_def=ToolDefinition(name="shell_run"),
        args={},
        result="exit status 0\n5 passed",
    )
    assert await cap.before_output_validate(_ctx(18, limit=20), output_context=None, output="Verified!") == "Verified!"

    # Structured `decide` output (dict) is never intercepted.
    assert await cap.before_output_validate(_ctx(18, limit=20), output_context=None, output={"message": "Patch"}) == {"message": "Patch"}
    await cap.after_run(_ctx(18), result="Verified!")


@pytest.mark.asyncio
async def test_verify_workspace_runs_forbid_paths_command_and_rubric(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    subprocess.run(["git", "init", "-b", "main"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True, capture_output=True)
    (repo / "auth").mkdir()
    (repo / "auth" / "login.py").write_text("ALLOW = False\n", encoding="utf-8")
    (repo / "notes.txt").write_text("v1\n", encoding="utf-8")
    subprocess.run(["git", "add", "-A"], cwd=repo, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "init"], cwd=repo, check=True, capture_output=True)

    # Simulate scope creep into auth/login.py on a notes ticket.
    (repo / "auth" / "login.py").write_text("ALLOW = True\n", encoding="utf-8")
    (repo / "notes.txt").write_text("v2\n", encoding="utf-8")

    skills_dir = tmp_path / "skills"
    _write_skill(
        skills_dir,
        "guard",
        "---\n"
        "name: guard\n"
        "description: Guardrails.\n"
        "verifiers:\n"
        "  - id: protect-auth\n"
        "    kind: forbid_paths\n"
        "    patterns: ['auth/**']\n"
        "  - id: notes-exist\n"
        "    kind: command\n"
        "    command: 'test -f notes.txt'\n"
        "  - id: in-scope\n"
        "    kind: rubric\n"
        "    question: 'Did the diff only touch notes.txt?'\n"
        "---\n"
        "Body.\n",
    )
    skills = SkillCatalog.load(skills_dir).for_role("Work/worker")

    def fake_judge(_messages: list[ModelMessage], _info: AgentInfo) -> ModelResponse:
        return ModelResponse(
            parts=[
                ToolCallPart(
                    tool_name="final_result",
                    args={"passed": False, "reason": "auth/login.py was modified outside scope."},
                    tool_call_id="j1",
                )
            ]
        )

    results = await verify_workspace(
        repo,
        skills,
        task_brief="Update notes.txt only",
        judge_model=FunctionModel(fake_judge),
    )
    by_id = {r.verifier_id: r for r in results}
    assert not by_id["protect-auth"].passed
    assert by_id["notes-exist"].passed
    assert not by_id["in-scope"].passed
    assert "auth/login.py" in by_id["in-scope"].detail
    summary = format_verifier_results(results)
    assert "1/3 passed" in summary
    assert "[FAIL] guard/protect-auth" in summary
    assert "[PASS] guard/notes-exist" in summary
    assert "[FAIL] guard/in-scope" in summary
