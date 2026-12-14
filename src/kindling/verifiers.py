"""Skill-attached verifiers: runtime enforcement, pre-merge checks, and repo audits.

Guardrails attach directly to ``harness/skills/<name>/SKILL.md`` frontmatter
(``verifiers:``) and run at three points:

1. **In-loop runtime** (``SkillVerifierCapability``): enforces ``tool_after_edit``
   verifiers (e.g. requiring ``shell_run`` after editing files) by injecting a
   low-budget reminder and bouncing premature finishes via ``ModelRetry``.
2. **Pre-merge gate** (``verify_workspace``): evaluates deterministic
   ``forbid_paths`` + ``command`` checks and optional yes/no ``rubric`` checks
   (backed by a fast judge model) on a workspace diff.
3. **Periodic audit** (``kindling verify-skills``): audits a repository against
   all configured skill verifiers, designed to be driven by ``tinderbox.schedule``.
"""

from __future__ import annotations

import fnmatch
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from pydantic import BaseModel
from pydantic_ai import Agent, ModelRetry, RunContext
from pydantic_ai.capabilities import AbstractCapability
from pydantic_ai.messages import ModelRequest, ToolCallPart, UserPromptPart
from pydantic_ai.models import Model, ModelRequestContext
from pydantic_ai.tools import ToolDefinition

from kindling.skills import Skill, SkillCatalog, SkillVerifier

_EDIT_SUFFIXES = ("edit_file", "write_file")
_DEFAULT_SKILLS_DIR = Path("harness/skills")


@dataclass(frozen=True)
class VerifierResult:
    """Outcome of running a single ``SkillVerifier``."""

    skill: str
    verifier_id: str
    kind: str
    passed: bool
    detail: str


class RubricVerdict(BaseModel):
    """Structured yes/no judgment returned by a small model for a ``rubric`` verifier."""

    passed: bool
    reason: str


@dataclass
class _RuntimeVerifierState:
    step: int = 0
    last_edit_step: int = 0
    tool_last_step: dict[str, int] | None = None
    reminded: set[str] | None = None
    bounced: set[str] | None = None

    def __post_init__(self) -> None:
        if self.tool_last_step is None:
            self.tool_last_step = {}
        if self.reminded is None:
            self.reminded = set()
        if self.bounced is None:
            self.bounced = set()


class SkillVerifierCapability(AbstractCapability[Any]):
    """In-loop Ring 1 capability enforcing ``tool_after_edit`` verifiers from ``SkillCatalog``.

    Tracks tool calls per ``ctx.run_id`` (safe under concurrent turns):
    - When the worker has edited files and a required tool (e.g. ``shell_run``)
      has not executed *after* the last edit, injects a reminder once remaining
      steps drop to ``remind_remaining`` (default 6).
    - If the worker attempts to finish ``work`` with an unsatisfied
      ``tool_after_edit`` verifier (and >=2 requests remain), raises ``ModelRetry``
      once so the worker runs the verification tool before closing the turn.
    """

    def __init__(
        self,
        *,
        catalog: SkillCatalog | None = None,
        directory: Path = _DEFAULT_SKILLS_DIR,
        role: str = "Work/worker",
        remind_remaining: int = 6,
    ) -> None:
        self._catalog = catalog
        self._directory = directory
        self._role = role
        self._remind_remaining = remind_remaining
        self._runs: dict[str, _RuntimeVerifierState] = {}

    def _tool_after_edit_verifiers(self) -> list[tuple[str, SkillVerifier]]:
        catalog = self._catalog if self._catalog is not None else SkillCatalog.load(self._directory)
        found: list[tuple[str, SkillVerifier]] = []
        for skill in catalog.for_role(self._role):
            for verifier in skill.verifiers:
                if verifier.kind == "tool_after_edit" and verifier.tool:
                    found.append((skill.name, verifier))
        return found

    def _state(self, run_id: str | None) -> _RuntimeVerifierState:
        key = run_id or "__default__"
        st = self._runs.get(key)
        if st is None:
            st = _RuntimeVerifierState()
            self._runs[key] = st
        return st

    def _unsatisfied(
        self,
        state: _RuntimeVerifierState,
        available_tools: set[str] | None = None,
    ) -> list[tuple[str, SkillVerifier]]:
        if state.last_edit_step == 0:
            return []
        missing: list[tuple[str, SkillVerifier]] = []
        assert state.tool_last_step is not None
        for skill_name, verifier in self._tool_after_edit_verifiers():
            tool_name = verifier.tool or ""
            if available_tools is not None and tool_name not in available_tools:
                continue
            if state.tool_last_step.get(tool_name, 0) < state.last_edit_step:
                missing.append((skill_name, verifier))
        return missing

    async def before_run(self, ctx: RunContext[Any]) -> None:
        self._runs[ctx.run_id or "__default__"] = _RuntimeVerifierState()

    async def after_run(self, ctx: RunContext[Any], *, result: Any) -> Any:
        self._runs.pop(ctx.run_id or "__default__", None)
        return result

    async def after_tool_execute(
        self,
        ctx: RunContext[Any],
        *,
        call: ToolCallPart,
        tool_def: ToolDefinition,
        args: dict[str, Any],
        result: Any,
    ) -> Any:
        state = self._state(ctx.run_id)
        state.step += 1
        assert state.tool_last_step is not None
        text = result if isinstance(result, str) else str(result)
        is_err = text.lstrip().startswith("error:")
        if call.tool_name.endswith(_EDIT_SUFFIXES) and not is_err:
            state.last_edit_step = state.step
            # New edits invalidate prior verification reminders/bounces.
            assert state.reminded is not None and state.bounced is not None
            state.reminded.clear()
            state.bounced.clear()
        else:
            state.tool_last_step[call.tool_name] = state.step
        return result

    async def before_model_request(
        self,
        ctx: RunContext[Any],
        request_context: ModelRequestContext,
    ) -> ModelRequestContext:
        if request_context.model_request_parameters.output_object is not None:
            return request_context
        available = {td.name for td in request_context.model_request_parameters.function_tools}
        if not any(name.endswith(_EDIT_SUFFIXES) for name in available):
            return request_context

        limits = getattr(ctx, "usage_limits", None)
        budget = getattr(limits, "request_limit", None)
        if not isinstance(budget, int) or budget <= 1:
            return request_context

        remaining = max(0, budget - ctx.usage.requests)
        if remaining > self._remind_remaining:
            return request_context

        state = self._state(ctx.run_id)
        assert state.reminded is not None
        missing = [
            (sname, v)
            for sname, v in self._unsatisfied(state, available)
            if v.id not in state.reminded
        ]
        if not missing or not request_context.messages:
            return request_context

        lines: list[str] = []
        for sname, v in missing:
            state.reminded.add(v.id)
            msg = v.message or f"Call `{v.tool}` after your latest edit to verify your changes."
            lines.append(f"[Verifier `{sname}/{v.id}` ({remaining} steps left): {msg}]")
        notice = "\n".join(lines)

        messages = list(request_context.messages)
        last = messages[-1]
        if isinstance(last, ModelRequest):
            messages[-1] = replace(last, parts=[*last.parts, UserPromptPart(content=notice)])
        else:
            messages.append(ModelRequest(parts=[UserPromptPart(content=notice)]))
        return replace(request_context, messages=messages)

    async def before_output_validate(
        self,
        ctx: RunContext[Any],
        *,
        output_context: Any,
        output: Any,
    ) -> Any:
        # Gate free-text `work` completion and direct `send_Patch` message tool;
        # never block `send_Delegate`, `send_Checkpoint`, or structured `decide`.
        is_direct_patch = getattr(ctx, "tool_name", None) == "send_Patch"
        if not isinstance(output, str) and not is_direct_patch:
            return output
        limits = getattr(ctx, "usage_limits", None)
        budget = getattr(limits, "request_limit", None)
        if isinstance(budget, int) and (budget - ctx.usage.requests) < 2:
            return output

        state = self._state(ctx.run_id)
        assert state.bounced is not None
        missing = [(sname, v) for sname, v in self._unsatisfied(state) if v.id not in state.bounced]
        if not missing:
            return output

        reasons: list[str] = []
        for sname, v in missing:
            state.bounced.add(v.id)
            msg = v.message or f"You edited files without calling `{v.tool}` afterwards. Run `{v.tool}` to verify before concluding."
            reasons.append(f"{sname}/{v.id}: {msg}")
        raise ModelRetry("Skill verifier check failed before finishing:\n" + "\n".join(reasons))


def skill_verifiers() -> SkillVerifierCapability:
    """Zero-arg factory for ``AgentConfig.capabilities`` (`kindling.verifiers:skill_verifiers`)."""
    return SkillVerifierCapability()


def _git_changed_and_diff(repo: Path, base_ref: str) -> tuple[list[str], str]:
    names = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", base_ref],
        text=True,
        capture_output=True,
        check=False,
    )
    untracked = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--others", "--exclude-standard"],
        text=True,
        capture_output=True,
        check=False,
    )
    changed = sorted({line.strip() for line in (names.stdout + "\n" + untracked.stdout).splitlines() if line.strip()})
    diff = subprocess.run(
        ["git", "-C", str(repo), "diff", base_ref],
        text=True,
        capture_output=True,
        check=False,
    ).stdout
    return changed, diff


def _matches_any_pattern(path: str, patterns: Sequence[str]) -> bool:
    norm = path.replace("\\", "/").lstrip("./")
    for pat in patterns:
        if fnmatch.fnmatch(norm, pat):
            return True
        if pat.startswith("**/") and fnmatch.fnmatch(norm, pat[3:]):
            return True
    return False


async def verify_workspace(
    repo: Path,
    skills: Sequence[Skill],
    *,
    base_ref: str = "HEAD",
    changed_files: Sequence[str] | None = None,
    diff_text: str | None = None,
    task_brief: str = "",
    judge_model: Model | str | None = None,
    command_timeout: float = 60.0,
) -> list[VerifierResult]:
    """Run all pre-merge / audit verifiers attached to ``skills`` against ``repo``.

    Evaluates:
    - ``forbid_paths`` against ``changed_files`` (or ``git diff base_ref``).
    - ``command`` as a subprocess in ``repo`` (exit code 0 = pass).
    - ``rubric`` via ``judge_model`` when supplied (otherwise reported as skipped/pass).
    """
    if changed_files is None or diff_text is None:
        auto_changed, auto_diff = _git_changed_and_diff(repo, base_ref)
        files = list(changed_files) if changed_files is not None else auto_changed
        diff = diff_text if diff_text is not None else auto_diff
    else:
        files = list(changed_files)
        diff = diff_text

    results: list[VerifierResult] = []
    for skill in skills:
        for verifier in skill.verifiers:
            if verifier.kind == "tool_after_edit":
                # Enforced in-loop by SkillVerifierCapability (not a static diff check).
                continue
            if verifier.kind == "forbid_paths":
                offenders = [f for f in files if _matches_any_pattern(f, verifier.patterns)]
                if offenders:
                    detail = verifier.message or f"disallowed path(s) modified: {', '.join(offenders)}"
                    results.append(VerifierResult(skill.name, verifier.id, verifier.kind, False, detail))
                else:
                    results.append(VerifierResult(skill.name, verifier.id, verifier.kind, True, f"checked {len(files)} file(s)"))
            elif verifier.kind == "command":
                assert verifier.command is not None
                proc = subprocess.run(
                    verifier.command,
                    shell=True,
                    cwd=repo,
                    text=True,
                    capture_output=True,
                    timeout=command_timeout,
                )
                tail = (proc.stderr or proc.stdout).strip()[-240:]
                results.append(
                    VerifierResult(
                        skill.name,
                        verifier.id,
                        verifier.kind,
                        proc.returncode == 0,
                        "ok" if proc.returncode == 0 else f"exit {proc.returncode}: {tail}",
                    )
                )
            elif verifier.kind == "rubric":
                assert verifier.question is not None
                if judge_model is None:
                    results.append(VerifierResult(skill.name, verifier.id, verifier.kind, True, "skipped (no judge model configured)"))
                    continue
                judge: Agent[None, RubricVerdict] = Agent(
                    judge_model,
                    output_type=RubricVerdict,
                    instructions=(
                        "You are a strict yes/no safety and scope verifier for a software factory. "
                        "Answer `passed: true` only if the diff clearly satisfies the checklist question; "
                        "otherwise return `passed: false` with a concise 1-sentence reason."
                    ),
                )
                prompt = (
                    f"Checklist question: {verifier.question}\n\n"
                    f"Task brief: {task_brief or '(not supplied)'}\n\n"
                    f"Changed files: {', '.join(files) or '(none)'}\n\n"
                    f"Unified diff (truncated to 12KB):\n{diff[:12000]}"
                )
                verdict = (await judge.run(prompt)).output
                results.append(VerifierResult(skill.name, verifier.id, verifier.kind, verdict.passed, verdict.reason))
    return results


def format_verifier_results(results: Sequence[VerifierResult]) -> str:
    """Format verifier outcomes as a concise terminal table."""
    if not results:
        return "No workspace verifiers matched."
    passed = sum(1 for r in results if r.passed)
    lines = [f"Skill verifiers: {passed}/{len(results)} passed"]
    for r in results:
        tag = "PASS" if r.passed else "FAIL"
        lines.append(f"  [{tag}] {r.skill}/{r.verifier_id} ({r.kind}): {r.detail}")
    return "\n".join(lines)
