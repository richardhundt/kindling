"""Meta-Harness autonomous outer-loop proposer, Ring 0 guard, and Tier 2 promotion gate.

Implements the outer evolution loop over ``evals/iter-NNN/`` archives:

1. **Ring 0 immutability guard** (``check_ring_boundary``): deterministically
   blocks any candidate patch touching files outside Ring 1–2 (``prompts/``,
   ``harness/``, and explicit Ring 1 middleware modules).
2. **Archive reader & Pareto frontier** (``load_archive``, ``is_pareto_improvement``):
   loads every historical iteration (including failed ones so the proposer
   never repeats dead ends) and ranks candidates on pass rate, friction, and
   token efficiency.
3. **Autonomous proposer** (``propose_harness_patch``, ``run_evolve_iteration``):
   gives a model-backed proposer read-only filesystem tools over the full
   ``evals/iter-*`` archive + Ring 1–2 edit tools in an isolated git worktree
   of Kindling, validates Ring boundaries + unit tests, then evaluates the
   candidate on the ``train`` split into the next ``evals/iter-NNN/``.
4. **Tier 2 promotion gate** (``promote_iteration``): replays a candidate
   ``harness.patch`` in an isolated worktree against the hidden ``held_out``
   split (never visible to the proposer) before merging to ``main``.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from firebox import Entry
from pydantic_ai import Agent
from pydantic_ai.exceptions import UsageLimitExceeded
from pydantic_ai.models import Model
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.settings import ModelSettings
from pydantic_ai.toolsets import FunctionToolset
from pydantic_ai.usage import UsageLimits

from kindling.capabilities import TurnBudget

from kindling.eval.diagnostics import DiagnosticReport, analyze_deployment
from kindling.eval.runner import (
    BenchmarkTask,
    EvalRunResult,
    next_iteration_dir,
    run_eval_with_actor,
)

# Explicit Ring 1–2 allowlist: everything else (charter, tinderbox, Gate,
# Workshop Docker isolation, eval runner, corpus, hidden graders) is Ring 0.
RING_1_2_PREFIXES: tuple[str, ...] = (
    "prompts/",
    "harness/",
)
RING_1_2_EXACT_FILES: frozenset[str] = frozenset(
    {
        "src/kindling/shell.py",
        "src/kindling/capabilities.py",
        "src/kindling/actors.py",
        "src/kindling/skills.py",
    }
)
_FAST_UNIT_TESTS: tuple[str, ...] = (
    "tests/test_shell_tools.py",
    "tests/test_capabilities.py",
    "tests/test_actors.py",
    "tests/test_skills.py",
    "tests/test_verifiers.py",
)

PROPOSER_INSTRUCTIONS = """You are the Meta-Harness proposer for Kindling, an autonomous software factory.

Your job is to diagnose why recent agent iterations failed or burned excessive tokens/turns,
and produce ONE focused, hypothesis-driven Ring 1–2 harness improvement inside your isolated
worktree of Kindling.

Mutability rules (strictly enforced):
- You MAY modify ONLY files under `prompts/`, `harness/` (including `harness/skills/<name>/SKILL.md`
  and `harness/capabilities.py`), or `src/kindling/shell.py`, `src/kindling/capabilities.py`,
  `src/kindling/actors.py`, `src/kindling/skills.py`.
- You MUST NOT touch Ring 0 files (`protocols/`, `src/kindling/eval/`, `evals/corpus.yml`,
  `src/kindling/workshop.py`, `src/kindling/sandbox.py`, or any test-grading logic).
- You MUST NOT overfit to specific task names, commit SHAs, or repository filenames in the
  corpus: every change must be a general software-engineering harness improvement.

Process:
1. Call `list_iterations()` to review scores, friction, and prior rejected/accepted hypotheses
   (do not repeat already-rejected ideas).
2. Inspect raw failure traces with `inspect_trace(iteration, task_id)` to find the highest-leverage
   mechanical or procedural failure mode.
3. Read `kindling.yml` first to confirm which role classes, prompts, skills, and capabilities are
   actually mounted in the active deployment (e.g. `Work/specifier` and `Work/worker`).
4. Read the relevant Ring 1–2 file(s) with `read_repo_file(path)` and apply ONE clean, minimal
   edit with `edit_repo_file` or `write_repo_file`.
5. Call `check_candidate()` to verify Ring 0 boundaries and fast unit tests pass.
6. Finish with a concise summary (no tool call) naming your hypothesis, changed files, and
   expected impact.
"""


def is_allowed_ring_path(rel_path: str) -> bool:
    """Return True iff ``rel_path`` falls inside the mutable Ring 1–2 surface."""
    norm = rel_path.replace("\\", "/").lstrip("./")
    if ".." in Path(norm).parts:
        return False
    if norm in RING_1_2_EXACT_FILES:
        return True
    return any(norm.startswith(prefix) for prefix in RING_1_2_PREFIXES)


def check_ring_boundary(changed_files: Sequence[str]) -> list[str]:
    """Return any paths in ``changed_files`` that violate Ring 0 immutability."""
    return [p for p in changed_files if not is_allowed_ring_path(p)]


def git_changed_files(repo: Path, base_ref: str = "HEAD") -> list[str]:
    """Return tracked modified and untracked workspace paths relative to ``repo``."""
    diff = subprocess.run(
        ["git", "-C", str(repo), "diff", "--name-only", base_ref],
        text=True,
        capture_output=True,
        check=True,
    )
    untracked = subprocess.run(
        ["git", "-C", str(repo), "ls-files", "--others", "--exclude-standard"],
        text=True,
        capture_output=True,
        check=True,
    )
    paths = {line.strip() for line in (diff.stdout + "\n" + untracked.stdout).splitlines() if line.strip()}
    return sorted(paths)


def git_unified_patch(repo: Path, base_ref: str = "HEAD") -> str:
    """Return a unified git patch covering all tracked + untracked Ring 1–2 changes in ``repo``."""
    with tempfile.TemporaryDirectory() as scratch:
        env = {**os.environ, "GIT_INDEX_FILE": str(Path(scratch) / "index")}
        subprocess.run(["git", "-C", str(repo), "read-tree", base_ref], env=env, check=True, capture_output=True)
        subprocess.run(["git", "-C", str(repo), "add", "-A"], env=env, check=True, capture_output=True)
        res = subprocess.run(
            ["git", "-C", str(repo), "diff", "--cached", base_ref],
            env=env,
            text=True,
            capture_output=True,
            check=True,
        )
        return res.stdout


@dataclass(frozen=True)
class ArchiveEntry:
    """Summary of one historical ``evals/iter-NNN/`` evaluation iteration."""

    name: str
    path: Path
    split: str
    passed: int
    total: int
    pass_rate: float
    avg_tokens_in: float
    avg_tokens_out: float
    avg_duration_s: float
    friction_total: int
    tool_errors: int
    edit_errors: int
    sandbox_denials: int
    limit_hits: int
    status: str
    hypothesis: str
    has_patch: bool
    task_outcomes: dict[str, str]


def load_archive(evals_dir: Path) -> list[ArchiveEntry]:
    """Load all ``evals/iter-*`` archives sorted chronologically by directory name."""
    entries: list[ArchiveEntry] = []
    if not evals_dir.is_dir():
        return entries
    for child in sorted(evals_dir.iterdir()):
        if not child.is_dir() or not child.name.startswith("iter-"):
            continue
        scores_path = child / "scores.json"
        if not scores_path.is_file():
            continue
        scores = json.loads(scores_path.read_text(encoding="utf-8"))
        diag_path = child / "diagnostics.json"
        diag = json.loads(diag_path.read_text(encoding="utf-8")) if diag_path.is_file() else {}
        manifest_path = child / "manifest.json"
        manifest = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}

        overall = diag.get("overall") or {}
        fric = overall.get("friction") or {}
        tool_err = int(fric.get("tool_errors", 0) or 0)
        edit_err = int(fric.get("edit_errors", 0) or 0)
        sandbox = int(fric.get("sandbox_denials", 0) or 0)
        limits = int(fric.get("limit_hits", 0) or 0)
        avg_dur = float(overall.get("avg_duration_s", 0.0) or 0.0)
        task_outcomes = {
            str(t.get("task_id", "")): ("PASS" if t.get("passed") else str(t.get("enactment_outcome", "FAIL")))
            for t in (scores.get("tasks") or [])
        }
        entries.append(
            ArchiveEntry(
                name=child.name,
                path=child,
                split=str(scores.get("split", "train")),
                passed=int(scores.get("passed", 0) or 0),
                total=int(scores.get("total", 0) or 0),
                pass_rate=float(scores.get("pass_rate", 0.0) or 0.0),
                avg_tokens_in=float(scores.get("avg_tokens_in", 0.0) or 0.0),
                avg_tokens_out=float(scores.get("avg_tokens_out", 0.0) or 0.0),
                avg_duration_s=avg_dur,
                friction_total=tool_err + edit_err + sandbox + limits,
                tool_errors=tool_err,
                edit_errors=edit_err,
                sandbox_denials=sandbox,
                limit_hits=limits,
                status=str(manifest.get("status", "baseline")),
                hypothesis=str(manifest.get("hypothesis", "")),
                has_patch=(child / "harness.patch").is_file(),
                task_outcomes=task_outcomes,
            )
        )
    return entries


def _project_entry(entry: ArchiveEntry, target_ids: set[str]) -> ArchiveEntry:
    """Project an archive entry onto ``target_ids`` so subset evaluations compare apples-to-apples."""
    if not target_ids or set(entry.task_outcomes) == target_ids:
        return entry
    sub_outcomes = {tid: entry.task_outcomes[tid] for tid in sorted(target_ids) if tid in entry.task_outcomes}
    if not sub_outcomes:
        return entry
    passed = sum(1 for v in sub_outcomes.values() if v == "PASS")
    total = len(sub_outcomes)
    # Recompute exact per-task tokens/friction/duration from scores.json + diagnostics.json when present.
    avg_in, avg_out, avg_dur = entry.avg_tokens_in, entry.avg_tokens_out, entry.avg_duration_s
    tool_err, edit_err, sandbox, limits = entry.tool_errors, entry.edit_errors, entry.sandbox_denials, entry.limit_hits
    scores_path = entry.path / "scores.json"
    if scores_path.is_file():
        sdata = json.loads(scores_path.read_text(encoding="utf-8"))
        sub_tasks = [t for t in (sdata.get("tasks") or []) if t.get("task_id") in target_ids]
        if sub_tasks:
            avg_in = sum(float(t.get("tokens_in", 0) or 0) for t in sub_tasks) / len(sub_tasks)
            avg_out = sum(float(t.get("tokens_out", 0) or 0) for t in sub_tasks) / len(sub_tasks)
    diag_path = entry.path / "diagnostics.json"
    if diag_path.is_file():
        ddata = json.loads(diag_path.read_text(encoding="utf-8"))
        sub_en = [en for en in (ddata.get("enactments") or []) if en.get("task_id") in target_ids]
        if sub_en:
            avg_dur = sum(float(en.get("duration_s", 0.0) or 0.0) for en in sub_en) / len(sub_en)
            tool_err = sum(int((en.get("friction") or {}).get("tool_errors", 0) or 0) for en in sub_en)
            edit_err = sum(int((en.get("friction") or {}).get("edit_errors", 0) or 0) for en in sub_en)
            sandbox = sum(int((en.get("friction") or {}).get("sandbox_denials", 0) or 0) for en in sub_en)
            limits = sum(int((en.get("friction") or {}).get("limit_hits", 0) or 0) for en in sub_en)
    return ArchiveEntry(
        name=entry.name,
        path=entry.path,
        split=entry.split,
        passed=passed,
        total=total,
        pass_rate=round(passed / total, 4),
        avg_tokens_in=avg_in,
        avg_tokens_out=avg_out,
        avg_duration_s=avg_dur,
        friction_total=tool_err + edit_err + sandbox + limits,
        tool_errors=tool_err,
        edit_errors=edit_err,
        sandbox_denials=sandbox,
        limit_hits=limits,
        status=entry.status,
        hypothesis=entry.hypothesis,
        has_patch=entry.has_patch,
        task_outcomes=sub_outcomes,
    )


def best_baseline(
    entries: Sequence[ArchiveEntry],
    *,
    split: str = "train",
    task_ids: Sequence[str] | None = None,
) -> ArchiveEntry | None:
    """Return the strongest prior entry on ``split`` covering ``task_ids`` (projected onto ``task_ids``)."""
    target = set(task_ids) if task_ids else None
    matching: list[ArchiveEntry] = []
    for e in entries:
        if e.split != split or e.total <= 0:
            continue
        if target is not None:
            if not (target <= set(e.task_outcomes)):
                continue
            matching.append(_project_entry(e, target))
        else:
            matching.append(e)
    if not matching:
        return None
    return max(
        matching,
        key=lambda e: (e.pass_rate, -e.friction_total, -e.avg_tokens_out, -e.avg_tokens_in),
    )


def is_pareto_improvement(candidate: ArchiveEntry, baseline: ArchiveEntry | None) -> tuple[bool, str]:
    """Decide whether ``candidate`` advances the Pareto frontier over ``baseline``."""
    if baseline is None:
        return True, "first baseline iteration"
    if candidate.pass_rate > baseline.pass_rate:
        return True, f"pass_rate improved ({baseline.pass_rate:.1%} -> {candidate.pass_rate:.1%})"
    if candidate.pass_rate < baseline.pass_rate:
        return False, f"pass_rate regressed ({baseline.pass_rate:.1%} -> {candidate.pass_rate:.1%})"
    # Equal pass_rate: accept if friction dropped or efficiency improved >=10% without adding friction.
    if candidate.friction_total < baseline.friction_total:
        return True, f"same pass_rate ({candidate.pass_rate:.1%}) with lower friction ({baseline.friction_total} -> {candidate.friction_total})"
    if candidate.friction_total == baseline.friction_total:
        if baseline.avg_tokens_out > 0 and candidate.avg_tokens_out <= baseline.avg_tokens_out * 0.90:
            return True, f"same pass_rate ({candidate.pass_rate:.1%}) with >=10% lower output tokens ({baseline.avg_tokens_out:.0f} -> {candidate.avg_tokens_out:.0f})"
        if baseline.avg_tokens_in > 0 and candidate.avg_tokens_in <= baseline.avg_tokens_in * 0.90:
            return True, f"same pass_rate ({candidate.pass_rate:.1%}) with >=10% lower input tokens ({baseline.avg_tokens_in:.0f} -> {candidate.avg_tokens_in:.0f})"
        if baseline.avg_duration_s > 0 and candidate.avg_duration_s <= baseline.avg_duration_s * 0.90:
            return True, f"same pass_rate ({candidate.pass_rate:.1%}) with >=10% lower duration ({baseline.avg_duration_s:.1f}s -> {candidate.avg_duration_s:.1f}s)"
    return False, f"no Pareto gain over {baseline.name} (pass_rate={candidate.pass_rate:.1%}, friction={candidate.friction_total})"


def summarize_trace(trace_path: Path, *, max_lines: int = 80) -> str:
    """Distill a raw ``traces/<task_id>.jsonl`` into a compact step-by-step tool/error summary."""
    if not trace_path.is_file():
        return f"trace not found: {trace_path}"
    rows = [json.loads(line) for line in trace_path.read_text(encoding="utf-8").splitlines() if line.strip()]
    out: list[str] = []
    calls: dict[str, list[str]] = {}
    for row in rows:
        ev = row.get("event") if isinstance(row.get("event"), dict) else {}
        t = ev.get("type")
        if t in ("STEP_STARTED", "STEP_FINISHED"):
            out.append(f"[{t}] {ev.get('stepName')}")
        elif t == "TOOL_CALL_START":
            cid = str(ev.get("toolCallId", ""))
            calls[cid] = [str(ev.get("toolCallName", "")), ""]
        elif t == "TOOL_CALL_ARGS":
            cid = str(ev.get("toolCallId", ""))
            if cid in calls:
                calls[cid][1] += str(ev.get("delta", ""))
        elif t == "TOOL_CALL_RESULT":
            cid = str(ev.get("toolCallId", ""))
            name, args = calls.get(cid, ["?", ""])
            content = str(ev.get("content", ""))
            flag = " [ERR]" if ev.get("isError") or content.lstrip().startswith("error:") else ""
            out.append(f"  {name}({args[:90]}){flag} -> {len(content)}ch: {content[:120]!r}")
        elif t == "CUSTOM" and ev.get("name") == "usage":
            out.append(f"  [usage] {json.dumps(ev.get('value'))}")
    if len(out) > max_lines:
        return "\n".join(out[:20] + [f"... ({len(out) - max_lines} middle events omitted) ..."] + out[-(max_lines - 20) :])
    return "\n".join(out) or "(empty trace)"


def _run_fast_unit_tests(worktree: Path) -> tuple[bool, str]:
    tests = [t for t in _FAST_UNIT_TESTS if (worktree / t).is_file()]
    if not tests:
        return True, "no fast unit tests present"
    env = {**os.environ, "PYDANTIC_AI_NO_BANNER": "1", "PYTHONPATH": str(worktree / "src")}
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", *tests],
        cwd=worktree,
        env=env,
        text=True,
        capture_output=True,
        timeout=120,
    )
    tail = (proc.stdout + "\n" + proc.stderr).strip()[-1200:]
    return proc.returncode == 0, tail


def build_proposer_toolset(
    *,
    evals_dir: Path,
    worktree: Path,
    live_data_dir: Path | None = None,
) -> FunctionToolset[None]:
    """Build the proposer's read-only archive tools + Ring 1–2 worktree edit tools."""
    wt_root = worktree.resolve()

    def _resolve_ring_path(path: str) -> Path:
        if not is_allowed_ring_path(path):
            raise ValueError(
                f"refused: '{path}' is outside mutable Ring 1-2 paths "
                f"(allowed prefixes: {RING_1_2_PREFIXES}, exact: {sorted(RING_1_2_EXACT_FILES)})"
            )
        target = (wt_root / path).resolve()
        if not target.is_relative_to(wt_root):
            raise ValueError(f"refused: '{path}' escapes worktree")
        return target

    def list_iterations() -> list[dict[str, Any]]:
        """List all prior evals/iter-NNN iterations with scores, friction, status, and hypothesis."""
        return [
            {
                "name": e.name,
                "split": e.split,
                "passed": f"{e.passed}/{e.total}",
                "pass_rate": e.pass_rate,
                "avg_tokens_in": round(e.avg_tokens_in),
                "avg_tokens_out": round(e.avg_tokens_out),
                "avg_duration_s": round(e.avg_duration_s, 1),
                "friction": {
                    "tool_errors": e.tool_errors,
                    "edit_errors": e.edit_errors,
                    "sandbox_denials": e.sandbox_denials,
                    "limit_hits": e.limit_hits,
                },
                "status": e.status,
                "hypothesis": e.hypothesis,
                "tasks": e.task_outcomes,
            }
            for e in load_archive(evals_dir)
        ]

    def inspect_trace(iteration: str, task_id: str) -> str:
        """Inspect a summarized AG-UI trace + grading stderr for ``iteration`` and ``task_id``."""
        iter_dir = (evals_dir / iteration).resolve()
        if not iter_dir.is_relative_to(evals_dir.resolve()):
            return "error: invalid iteration name"
        safe = re.sub(r"[^A-Za-z0-9._-]+", "_", task_id)
        trace_summary = summarize_trace(iter_dir / "traces" / f"{safe}.jsonl")
        grade_note = ""
        scores_path = iter_dir / "scores.json"
        if scores_path.is_file():
            scores = json.loads(scores_path.read_text(encoding="utf-8"))
            for t in scores.get("tasks") or []:
                if t.get("task_id") == task_id:
                    grade_note = f"\n--- grade (passed={t.get('passed')}) ---\n{t.get('stderr_tail', '')}"
                    break
        return trace_summary + grade_note

    def read_iteration_patch(iteration: str) -> str:
        """Read ``harness.patch`` from a prior iteration (to see what was already tried)."""
        patch_path = (evals_dir / iteration / "harness.patch").resolve()
        if not patch_path.is_relative_to(evals_dir.resolve()) or not patch_path.is_file():
            return f"no harness.patch for {iteration}"
        return patch_path.read_text(encoding="utf-8")[:16000]

    def live_diagnostics() -> str:
        """Return Tier 0 diagnostics from the live Kindling deployment (if configured)."""
        if live_data_dir is None or not (live_data_dir / "work.log").is_file():
            return "no live Tier 0 deployment log available"
        rep: DiagnosticReport = analyze_deployment(live_data_dir)
        return json.dumps(rep.to_dict(), indent=2)[:12000]

    def list_ring_files() -> list[str]:
        """List all Ring 1–2 files currently mutable in the Kindling worktree."""
        found: list[str] = []
        for exact in sorted(RING_1_2_EXACT_FILES):
            if (wt_root / exact).is_file():
                found.append(exact)
        for prefix in RING_1_2_PREFIXES:
            base = wt_root / prefix
            if base.is_dir():
                for p in sorted(base.rglob("*")):
                    if p.is_file() and "__pycache__" not in p.parts:
                        found.append(str(p.relative_to(wt_root)))
        return found

    def read_repo_file(path: str, start_line: int = 1, end_line: int | None = None) -> str:
        """Read a bounded, line-numbered slice of any non-held-out file in the Kindling worktree."""
        norm = path.replace("\\", "/").lstrip("./")
        if norm == "evals/corpus.yml" or norm.startswith("evals/"):
            return "error: evals/ files are off-limits to read_repo_file; use list_iterations/inspect_trace for train archive access"
        target = (wt_root / path).resolve()
        if not target.is_relative_to(wt_root) or not target.is_file():
            return f"error: '{path}' is not a readable file in the worktree"
        lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
        start = max(1, start_line)
        stop = min(len(lines), end_line if end_line is not None else start + 199)
        body = "\n".join(f"{i}: {lines[i - 1]}" for i in range(start, stop + 1))
        return f"# {path}: lines {start}-{stop} of {len(lines)}\n{body}"

    def edit_repo_file(path: str, target: str, replacement: str) -> str:
        """Surgically replace a unique snippet inside a Ring 1–2 file."""
        try:
            file_path = _resolve_ring_path(path)
        except ValueError as err:
            return f"error: {err}"
        if not file_path.is_file():
            return f"error: '{path}' does not exist (use write_repo_file to create new files)"
        content = file_path.read_text(encoding="utf-8")
        count = content.count(target)
        if count == 0:
            return f"error: target snippet not found in '{path}'"
        if count > 1:
            return f"error: target snippet matched {count} times in '{path}'; include more context"
        file_path.write_text(content.replace(target, replacement, 1), encoding="utf-8")
        return f"edited {path}"

    def write_repo_file(path: str, text: str) -> str:
        """Create or overwrite a Ring 1–2 file (such as a new ``harness/skills/<name>/SKILL.md``)."""
        try:
            file_path = _resolve_ring_path(path)
        except ValueError as err:
            return f"error: {err}"
        file_path.parent.mkdir(parents=True, exist_ok=True)
        file_path.write_text(text, encoding="utf-8")
        return f"wrote {len(text)} chars to {path}"

    def check_candidate() -> str:
        """Verify Ring 0 boundaries and run fast Kindling unit tests in the candidate worktree."""
        changed = git_changed_files(wt_root)
        if not changed:
            return "error: no Ring 1-2 files modified yet"
        violations = check_ring_boundary(changed)
        if violations:
            return f"error: Ring 0 violation on: {violations}"
        ok, tail = _run_fast_unit_tests(wt_root)
        if not ok:
            return f"error: unit tests failed:\n{tail}"
        return f"OK: {len(changed)} Ring 1-2 file(s) changed ({changed}) and unit tests passed."

    return FunctionToolset(
        [
            list_iterations,
            inspect_trace,
            read_iteration_patch,
            live_diagnostics,
            list_ring_files,
            read_repo_file,
            edit_repo_file,
            write_repo_file,
            check_candidate,
        ]
    )


@dataclass(frozen=True)
class ProposalOutcome:
    """Result of one autonomous Meta-Harness proposal + Tier 1 evaluation step."""

    iteration_dir: Path
    hypothesis: str
    changed_files: list[str]
    patch_text: str
    pareto_improved: bool
    pareto_reason: str
    eval_result: EvalRunResult | None


async def propose_harness_patch(
    *,
    root: Path,
    evals_dir: Path,
    worktree: Path,
    model: Model | str,
    settings: ModelSettings | None = None,
    request_limit: int = 40,
    stream: bool = False,
    live_data_dir: Path | None = None,
) -> tuple[str, list[str], str]:
    """Run the proposer agent inside ``worktree`` and return ``(hypothesis, changed_files, patch_text)``."""
    toolset = build_proposer_toolset(evals_dir=evals_dir, worktree=worktree, live_data_dir=live_data_dir)
    agent: Agent[None, str] = Agent(
        model,
        output_type=str,
        instructions=PROPOSER_INSTRUCTIONS,
        toolsets=[toolset],
        capabilities=[TurnBudget()],
        model_settings=settings,
    )
    prompt = (
        "Inspect the eval archive, identify the single highest-leverage Ring 1–2 improvement "
        "not yet tried, apply it cleanly in the worktree, verify with `check_candidate()`, and summarize your hypothesis."
    )
    hypothesis = ""
    try:
        async with agent.iter(prompt, usage_limits=UsageLimits(request_limit=request_limit)) as run:
            async for node in run:
                if stream and Agent.is_call_tools_node(node):
                    for part in node.model_response.parts:
                        tname = getattr(part, "tool_name", None)
                        if tname:
                            args_preview = str(getattr(part, "args", ""))[:90]
                            print(f"  [proposer] tool {tname}({args_preview})", flush=True)
            if run.result is not None:
                hypothesis = str(run.result.output).strip()
    except UsageLimitExceeded:
        changed_so_far = git_changed_files(worktree)
        if not changed_so_far:
            raise
        hypothesis = f"(reached request_limit={request_limit} after editing {', '.join(changed_so_far)})"
    changed = git_changed_files(worktree)
    violations = check_ring_boundary(changed)
    if violations:
        raise RuntimeError(f"Proposer violated Ring 0 boundary: {violations}")
    if changed:
        ok, tail = _run_fast_unit_tests(worktree)
        if not ok:
            raise RuntimeError(f"Proposer candidate failed unit tests:\n{tail}")
    patch_text = git_unified_patch(worktree)
    return hypothesis, changed, patch_text


def model_from_entry(entry: Entry) -> tuple[Model | str, ModelSettings | None, int]:
    """Build a Pydantic AI model, settings, and request_limit from a Firebox agent Entry."""
    cfg = entry.config
    m = cfg.get("model") or {}
    name = str(m["name"])
    url = m.get("url")
    key_env = m.get("key_env")
    api_key = os.environ.get(key_env) if key_env else None
    model: Model | str = OpenAIChatModel(name, provider=OpenAIProvider(base_url=url, api_key=api_key)) if url else name
    raw_settings = dict(cfg.get("settings") or {})
    limits = cfg.get("limits") or {}
    if isinstance(limits, dict) and limits.get("max_tokens") is not None and "max_tokens" not in raw_settings:
        raw_settings["max_tokens"] = limits["max_tokens"]
    req_limit = int(limits.get("request_limit", 20)) if isinstance(limits, dict) and limits.get("request_limit") else 20
    return model, (ModelSettings(**raw_settings) if raw_settings else None), req_limit


def _clone_kindling_worktree(root: Path, dest: Path) -> None:
    """Create a clean ephemeral git clone of ``root`` at ``HEAD`` (with uncommitted Ring 1–2 edits copied if dirty)."""
    subprocess.run(
        ["git", "clone", "--quiet", "--no-hardlinks", str(root), str(dest)],
        check=True,
        capture_output=True,
        text=True,
    )


def _retarget_entry_paths(entry: Entry, worktree: Path) -> Entry:
    """Point relative ``prompts`` / ``directory`` paths on ``entry`` at ``worktree``."""
    cfg = dict(entry.config)
    for key in ("prompts", "directory"):
        val = cfg.get(key)
        if isinstance(val, str):
            p = Path(val)
            if not p.is_absolute():
                cfg[key] = str((worktree / p).resolve())
    return entry.model_copy(update={"config": cfg})


async def run_evolve_iteration(
    *,
    root: Path,
    evals_dir: Path,
    tasks: Sequence[BenchmarkTask],
    proposer_entry: Entry,
    worker_entry: Entry,
    specifier_entry: Entry | None = None,
    explorer_entry: Entry | None = None,
    challenger_entry: Entry | None = None,
    readiness_entry: Entry | None = None,
    reviewer_entry: Entry | None = None,
    extra_entries: Sequence[Entry] = (),
    workshop_overrides: dict[str, Any] | None = None,
    passes: int = 1,
    timeout_per_task: float = 1800.0,
    stream: bool = False,
    live_data_dir: Path | None = None,
) -> ProposalOutcome:
    """Run one full Meta-Harness autonomous iteration: propose → validate → Tier 1 eval → Pareto archive."""
    prior = load_archive(evals_dir)
    baseline = best_baseline(prior, split="train", task_ids=[t.id for t in tasks])
    out_dir = next_iteration_dir(evals_dir)

    print(f"[evolve] starting proposer against {evals_dir} ({len(prior)} prior iterations)...", flush=True)
    model, settings, req_limit = model_from_entry(proposer_entry)
    with tempfile.TemporaryDirectory(prefix="kindling-evolve-") as tmp:
        wt = Path(tmp) / "kindling"
        _clone_kindling_worktree(root, wt)

        hypothesis, changed, patch_text = await propose_harness_patch(
            root=root,
            evals_dir=evals_dir,
            worktree=wt,
            model=model,
            settings=settings,
            request_limit=max(40, req_limit),
            stream=stream,
            live_data_dir=live_data_dir,
        )
        print(f"[evolve] proposer finished: changed={changed}", flush=True)
        print(f"[evolve] hypothesis: {hypothesis[:300]}", flush=True)
        if not changed or not patch_text.strip():
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / "manifest.json").write_text(
                json.dumps({"status": "noop", "hypothesis": hypothesis, "changed_files": []}, indent=2),
                encoding="utf-8",
            )
            return ProposalOutcome(
                iteration_dir=out_dir,
                hypothesis=hypothesis,
                changed_files=[],
                patch_text="",
                pareto_improved=False,
                pareto_reason="proposer made no file changes",
                eval_result=None,
            )

        # If any Ring 1 Python file changed, run Tier 1 eval in a fresh Python
        # subprocess with `wt/src` first on PYTHONPATH so candidate code loads cleanly.
        touches_python = any(path.endswith(".py") for path in changed)
        if touches_python:
            # Copy local gitignored patch overlay into `wt` so firebox loads endpoints.
            local_patch = root / "kindling.patch.yml"
            if local_patch.is_file():
                (wt / "kindling.patch.yml").write_text(local_patch.read_text(encoding="utf-8"), encoding="utf-8")
            # Symlink sibling repos / evals corpus via absolute --corpus path.
            cmd = [
                sys.executable,
                "-m",
                "kindling",
                "eval",
                "run",
                "--corpus",
                str((evals_dir / "corpus.yml").resolve()),
                "--split",
                "train",
                "--deployment",
                str((wt / "kindling.yml").resolve()),
                "--out",
                str(out_dir.resolve()),
                "--passes",
                str(passes),
                "--timeout",
                str(timeout_per_task),
            ]
            if reviewer_entry is not None:
                cmd.append("--with-reviewer")
            if stream:
                cmd.append("--stream")
            for task in tasks:
                cmd.extend(["--task", task.id])
            env = {**os.environ, "PYDANTIC_AI_NO_BANNER": "1", "PYTHONPATH": str((wt / "src").resolve())}
            subprocess.run(cmd, cwd=wt, env=env, check=True)
            (out_dir / "harness.patch").write_text(patch_text, encoding="utf-8")
            manifest_path = out_dir / "manifest.json"
            mdata = json.loads(manifest_path.read_text(encoding="utf-8")) if manifest_path.is_file() else {}
            mdata.update({"hypothesis": hypothesis, "changed_files": changed, "status": "evaluating"})
            manifest_path.write_text(json.dumps(mdata, indent=2, sort_keys=True), encoding="utf-8")
            eval_res = None
        else:
            # Ring 2 edits (prompts / skills): evaluate directly with paths retargeted to `wt`.
            cand_worker = _retarget_entry_paths(worker_entry, wt)
            cand_specifier = _retarget_entry_paths(specifier_entry, wt) if specifier_entry is not None else None
            cand_explorer = _retarget_entry_paths(explorer_entry, wt) if explorer_entry is not None else None
            cand_challenger = _retarget_entry_paths(challenger_entry, wt) if challenger_entry is not None else None
            cand_readiness = _retarget_entry_paths(readiness_entry, wt) if readiness_entry is not None else None
            cand_reviewer = _retarget_entry_paths(reviewer_entry, wt) if reviewer_entry is not None else None
            cand_extra = [_retarget_entry_paths(e, wt) for e in extra_entries]

            eval_res = await run_eval_with_actor(
                tasks,
                root=root,
                out_dir=out_dir,
                split="train",
                worker_entry=cand_worker,
                specifier_entry=cand_specifier,
                explorer_entry=cand_explorer,
                challenger_entry=cand_challenger,
                readiness_entry=cand_readiness,
                reviewer_entry=cand_reviewer,
                extra_entries=cand_extra,
                workshop_overrides=workshop_overrides,
                passes=passes,
                timeout_per_task=timeout_per_task,
                stream=stream,
                harness_patch_text=patch_text,
                manifest_extra={"hypothesis": hypothesis, "changed_files": changed, "status": "evaluating"},
            )

    cand_entries = [e for e in load_archive(evals_dir) if e.name == out_dir.name]
    improved, reason = is_pareto_improvement(cand_entries[0], baseline) if cand_entries else (False, "missing archive entry")

    manifest_path = out_dir / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["status"] = "candidate" if improved else "rejected"
    manifest["pareto_reason"] = reason
    manifest["baseline"] = baseline.name if baseline else None
    manifest_path.write_text(json.dumps(manifest, indent=2, sort_keys=True), encoding="utf-8")

    return ProposalOutcome(
        iteration_dir=out_dir,
        hypothesis=hypothesis,
        changed_files=changed,
        patch_text=patch_text,
        pareto_improved=improved,
        pareto_reason=reason,
        eval_result=eval_res,
    )


async def promote_iteration(
    *,
    root: Path,
    iteration_dir: Path,
    held_out_tasks: Sequence[BenchmarkTask],
    worker_entry: Entry,
    specifier_entry: Entry | None = None,
    explorer_entry: Entry | None = None,
    challenger_entry: Entry | None = None,
    readiness_entry: Entry | None = None,
    reviewer_entry: Entry | None = None,
    extra_entries: Sequence[Entry] = (),
    workshop_overrides: dict[str, Any] | None = None,
    passes: int = 1,
    timeout_per_task: float = 1800.0,
) -> EvalRunResult:
    """Tier 2 promotion gate: apply ``iteration_dir/harness.patch`` in an isolated clone and run ``held_out``."""
    patch_file = iteration_dir / "harness.patch"
    if not patch_file.is_file():
        raise FileNotFoundError(f"no harness.patch found in {iteration_dir}")
    patch_text = patch_file.read_text(encoding="utf-8")

    out_dir = iteration_dir.parent / f"{iteration_dir.name}-heldout"
    with tempfile.TemporaryDirectory(prefix="kindling-promote-") as tmp:
        wt = Path(tmp) / "kindling"
        _clone_kindling_worktree(root, wt)
        apply = subprocess.run(
            ["git", "-C", str(wt), "apply", "--index", "-"],
            input=patch_text,
            text=True,
            capture_output=True,
        )
        if apply.returncode != 0:
            raise RuntimeError(f"failed to apply {patch_file}:\n{apply.stderr}")
        changed = git_changed_files(wt)
        violations = check_ring_boundary(changed)
        if violations:
            raise RuntimeError(f"Refused promotion: patch violates Ring 0 boundary: {violations}")
        ok, tail = _run_fast_unit_tests(wt)
        if not ok:
            raise RuntimeError(f"Refused promotion: candidate failed unit tests:\n{tail}")

        return await run_eval_with_actor(
            held_out_tasks,
            root=root,
            out_dir=out_dir,
            split="held_out",
            worker_entry=_retarget_entry_paths(worker_entry, wt),
            specifier_entry=_retarget_entry_paths(specifier_entry, wt) if specifier_entry is not None else None,
            explorer_entry=_retarget_entry_paths(explorer_entry, wt) if explorer_entry is not None else None,
            challenger_entry=_retarget_entry_paths(challenger_entry, wt) if challenger_entry is not None else None,
            readiness_entry=_retarget_entry_paths(readiness_entry, wt) if readiness_entry is not None else None,
            reviewer_entry=_retarget_entry_paths(reviewer_entry, wt) if reviewer_entry is not None else None,
            extra_entries=[_retarget_entry_paths(e, wt) for e in extra_entries],
            workshop_overrides=workshop_overrides,
            passes=passes,
            timeout_per_task=timeout_per_task,
            stream=stream,
            harness_patch_text=patch_text,
            manifest_extra={"promoted_from": iteration_dir.name, "status": "held_out_gate"},
        )
