"""Wave-based chronological longitudinal evaluation runner for Kindling.

Runs a chronological sequence of ``BenchmarkTask`` items in waves of size *W*
through the real Kindling ``Work`` factory while maintaining persistent
cross-wave memory across four comparable ablation arms:

- ``stateless`` (L0): No persistent memory across waves (fresh anchor).
- ``ungated`` (L1): Append-only prose rulebook updated after every wave with no
  corroboration gating, no authority tiers, and no TTL pruning (Pantry drift
  control).
- ``medallion`` (L3a / L3b): Persistent Medallion ``KnowledgeService`` with
  strict Gate role separation (Bronze-only ``Elephant`` Reflector -> typed
  ``TypedConventionPromoter`` -> task-throughput epoch clock & TTL sweep ->
  ``KbHydrationCapability`` delivering only active Silver/Gold conventions).

Zero benchmark leakage: post-wave reflection digests expose ONLY factory-
observable artifacts (task title/brief excerpt, worker commit diff, reviewer
``Return``/``Drop`` feedback, and post-merge CI pass/fail tracebacks). Hidden
``test_patch``, ``gold_patch``, and ``test_files`` sources are never passed to
any reflector.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

import yaml
from firebox import Entry
from pydantic import BaseModel, ConfigDict, Field
from pydantic_ai import Agent
from pydantic_ai.messages import ModelMessage
from pydantic_ai.models.openai import OpenAIChatModel, OpenAIChatModelSettings
from pydantic_ai.providers.openai import OpenAIProvider
from pydantic_ai.usage import UsageLimits

from tinderbox.actors.memory import trim_history_window
from tinderbox.knowledge import Entity, EntityVersion, Grounding, Join, Ontology, ParsedQuery, Put, Ref
from tinderbox.promotion import evaluate_and_apply
from tinderbox.service import KnowledgeService

from kindling.hydration import hydrate_task_context
from kindling.medallion import BINDING_TIERS, TypedConventionPromoter, active_version_at
from kindling.profiles import (
    advance_task_epoch,
    current_scope_epoch,
    is_epoch_active,
    sweep_expired_epochs,
    task_ttl_for,
)
from kindling.reflector import ElephantMemory
from kindling.skills import SkillCatalog, SkillHydrationCapability

from kindling.eval.diagnostics import (
    DiagnosticReport,
    EnactmentReport,
    export_archive,
    summarize_enactments,
)
from kindling.eval.runner import (
    BenchmarkTask,
    EvalRunResult,
    TaskEvalResult,
    _collect_provenance,
    run_eval_with_actor,
)

LongitudinalArm = Literal["stateless", "ungated", "medallion"]

UNGATED_REFLECTOR_SYSTEM = """\
You maintain a shared engineering rulebook for developers working on this repository.
After each wave of completed tasks, inspect the factory-observable summary (task briefs,
worker diffs, reviewer feedback, and post-merge CI pass/fail tracebacks) and write
1 to 4 concise, concrete prose rules or lessons to append to the team rulebook so future
workers avoid pitfalls and pass tests faster.

Guidelines:
- Keep each lesson concise (1-2 sentences) and directly actionable.
- Focus on reusable repository patterns, test commands, pitfalls, and invariants.
- Return an empty `lessons` list only if the wave revealed nothing noteworthy.
"""

MEDALLION_REFLECTOR_SYSTEM = """\
You are the persistent Elephant Foreman (Reflector) of a software factory.
After each wave of completed tasks, you inspect ONLY factory-observable artifacts
(task briefs, worker diffs, reviewer verdicts, and post-merge CI pass/fail tracebacks),
along with your prior Elephant memory and all currently active KB Conventions.

Your job is to propose grounded **Bronze** Convention records, corroborate existing
Bronze or Silver Conventions when a new task confirms them, and flag contradicted
Silver Conventions for superseding. You hold Bronze-only write authority; an
independent typed promoter promotes worthy conventions to Silver and enforces TTLs.

Rules:
1. Propose ONLY general, reusable codebase conventions, test-runner contracts,
   subsystem invariants, or recurring pitfalls (0 to 3 proposals per wave).
   NEVER write one-off ticket trivia (e.g. an exact edit for a single issue ID).
2. Keep every `summary` crisp, concrete, and actionable (1-2 sentences, <= 240 chars).
   Concise high-signal rules help workers; vague platitudes or bloat hurt them.
3. Use stable `snake_case` `convention_id`s. Whenever a task in this wave confirms an
   existing active Bronze or Silver Convention, list its exact `convention_id` in
   `corroborations` with the confirming `witness_task_ids` instead of duplicating it.
4. Choose `check_kind` honestly:
   - Use `"test"`, `"lint"`, or `"gate"` ONLY for mechanically verifiable test-runner
     invocations, required flags/settings, or hard API/SQL/migration contracts directly
     verified by passing tests or a reviewer catch.
   - Use `"prose"` for general engineering heuristics, pitfalls, and design guidance
     (these require corroboration across >= 2 distinct tasks before entering Silver).
5. Choose `severity="critical"` ONLY for irreversible data-loss, migration corruption,
   or security/auth invariants; use `"medium"` or `"low"` for ordinary conventions.
6. List an active Silver `convention_id` in `supersede_ids` ONLY when empirical
   evidence in this wave directly contradicts or obsoletes it.
7. Update `patterns` with up to 8 short cross-wave observations you want to remember
   across future waves.
"""


class ReflectorModelConfig(BaseModel):
    """Model & sampling configuration for the post-wave Reflector / Foreman."""

    model_config = ConfigDict(extra="forbid")

    name: str = "qwen/qwen4-35b-a3b"
    url: str = "https://openrouter.ai/api/v1"
    key_env: str = "OPENROUTER_API_KEY"
    temperature: float = 1.0
    top_p: float | None = None
    reasoning_effort: str | None = "low"
    max_tokens: int = 16384
    timeout: float = 180.0
    max_history_messages: int = 12


class UngatedLessonsOutput(BaseModel):
    """Structured output for the L1 ungated prose rulebook extractor."""

    model_config = ConfigDict(extra="forbid")

    lessons: list[str] = Field(default_factory=list)


class ProposedConvention(BaseModel):
    """One Bronze Convention hypothesis emitted by the Medallion Reflector."""

    model_config = ConfigDict(extra="forbid")

    convention_id: str
    kind: Literal["convention", "pitfall", "invariant"] = "convention"
    summary: str
    severity: Literal["low", "medium", "high", "critical"] = "medium"
    check_kind: Literal["prose", "lint", "test", "gate", "protocol"] = "prose"
    witness_task_ids: list[str] = Field(default_factory=list)
    target_roles: list[str] = Field(default_factory=lambda: ["Work/worker", "Work/reviewer"])


class CorroborationItem(BaseModel):
    """Corroboration linking an existing active Convention to new witness task(s)."""

    model_config = ConfigDict(extra="forbid")

    convention_id: str
    witness_task_ids: list[str] = Field(default_factory=list)
    reason: str = ""


class WaveReflectionOutput(BaseModel):
    """Structured output of the Medallion Elephant Reflector for one wave."""

    model_config = ConfigDict(extra="forbid")

    proposals: list[ProposedConvention] = Field(default_factory=list)
    corroborations: list[CorroborationItem] = Field(default_factory=list)
    supersede_ids: list[str] = Field(default_factory=list)
    patterns: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class TaskDigest:
    """Leak-free, strictly factory-observable summary of one completed task."""

    task_id: str
    title: str
    brief_excerpt: str
    passed: bool
    enactment_outcome: str
    passes: int
    diff_stat: str = ""
    diff_excerpt: str = ""
    reviewer_returns: tuple[dict[str, Any], ...] = ()
    ci_failure_tail: str = ""


@dataclass
class WaveMetrics:
    """Longitudinal telemetry snapshot recorded after one wave."""

    wave_index: int
    task_ids: list[str]
    epoch_before: int
    epoch_after: int
    wave_passed: int
    wave_total: int
    wave_pass_rate: float
    cumulative_passed: int
    cumulative_total: int
    cumulative_pass_rate: float
    hydrated_conventions_before: list[dict[str, Any]] = field(default_factory=list)
    hydrated_chars_before: int = 0
    ungated_rule_count_before: int = 0
    active_bronze_after: int = 0
    active_silver_after: int = 0
    active_gold_after: int = 0
    proposed_ids: list[str] = field(default_factory=list)
    corroborated_ids: list[str] = field(default_factory=list)
    promoted_ids: list[str] = field(default_factory=list)
    escalated_ids: list[str] = field(default_factory=list)
    superseded_ids: list[str] = field(default_factory=list)
    expired_ids: list[str] = field(default_factory=list)
    ungated_added: list[str] = field(default_factory=list)
    reflector_tokens_in: int = 0
    reflector_tokens_out: int = 0
    patterns: list[str] = field(default_factory=list)


@dataclass
class LongitudinalRunResult:
    """Combined evaluation + longitudinal learning trajectory across all waves."""

    eval_result: EvalRunResult
    arm: LongitudinalArm
    wave_size: int
    waves: list[WaveMetrics]
    reflector_tokens_in: int = 0
    reflector_tokens_out: int = 0
    final_conventions: list[dict[str, Any]] = field(default_factory=list)
    ungated_rulebook: list[str] = field(default_factory=list)


UngatedReflectorFn = Callable[
    [int, Sequence[TaskDigest], Sequence[str]],
    Awaitable[tuple[UngatedLessonsOutput, int, int]],
]
MedallionReflectorFn = Callable[
    [int, Sequence[TaskDigest], Sequence[dict[str, Any]], ElephantMemory],
    Awaitable[tuple[WaveReflectionOutput, int, int]],
]
WaveExecutorFn = Callable[
    [Sequence[BenchmarkTask], Path, Callable[[KnowledgeService, BenchmarkTask], Awaitable[None]] | None],
    Awaitable[EvalRunResult],
]


def order_chronologically(tasks: Sequence[BenchmarkTask]) -> list[BenchmarkTask]:
    """Return *tasks* sorted stably by ``created_at`` when present (preserving original order on ties/missing)."""
    if not any(t.created_at for t in tasks):
        return list(tasks)
    indexed = list(enumerate(tasks))
    indexed.sort(key=lambda pair: (pair[1].created_at or "", pair[0]))
    return [t for _, t in indexed]


def partition_waves(tasks: Sequence[BenchmarkTask], wave_size: int) -> list[list[BenchmarkTask]]:
    """Partition *tasks* into sequential waves of at most *wave_size* items."""
    size = max(1, int(wave_size))
    ordered = order_chronologically(tasks)
    return [ordered[i : i + size] for i in range(0, len(ordered), size)]


def build_wave_digest(
    wave_tasks: Sequence[BenchmarkTask],
    task_results: Sequence[TaskEvalResult],
    enactments: Sequence[EnactmentReport],
) -> list[TaskDigest]:
    """Build strictly leak-free, factory-observable digests for one completed wave.

    Never reads ``BenchmarkTask.test_patch``, ``gold_patch``, or ``test_files``.
    """
    res_by_id = {r.task_id: r for r in task_results}
    rep_by_id = {e.task_id: e for e in enactments}
    digests: list[TaskDigest] = []
    for task in wave_tasks:
        res = res_by_id.get(task.id)
        rep = rep_by_id.get(task.id)
        returns: list[dict[str, Any]] = []
        if rep is not None:
            for rev in rep.rejected_reviews:
                returns.append(
                    {
                        "pass_number": rev.pass_number,
                        "kind": rev.kind,
                        "fix": rev.fix_or_reason.strip()[:500],
                    }
                )
        passed = bool(res.passed) if res is not None else False
        ci_tail = ""
        if res is not None and not passed:
            raw_tail = (res.grade_stdout_tail or res.stderr_tail or "").strip()
            ci_tail = raw_tail[-1200:]
        digests.append(
            TaskDigest(
                task_id=task.id,
                title=task.title.strip()[:200],
                brief_excerpt=task.brief.strip()[:500],
                passed=passed,
                enactment_outcome=res.enactment_outcome if res is not None else "missing",
                passes=res.passes if res is not None else 0,
                diff_stat=(res.diff_stat.strip()[:600] if res is not None else ""),
                diff_excerpt=(res.diff_patch.strip()[:2000] if res is not None else ""),
                reviewer_returns=tuple(returns),
                ci_failure_tail=ci_tail,
            )
        )
    return digests


def format_wave_digest(wave_index: int, digests: Sequence[TaskDigest]) -> str:
    """Render *digests* into a compact prompt section for the post-wave Reflector."""
    passed = sum(1 for d in digests if d.passed)
    lines = [f"## Wave {wave_index} Completed ({passed}/{len(digests)} passed post-merge CI)"]
    for d in digests:
        status = "PASS" if d.passed else "FAIL"
        lines.append(f"\n### Task `{d.task_id}` [{status}] (outcome={d.enactment_outcome}, passes={d.passes})")
        lines.append(f"- Title: {d.title}")
        if d.brief_excerpt:
            lines.append(f"- Brief excerpt: {d.brief_excerpt}")
        if d.diff_stat:
            lines.append(f"- Worker diff stat:\n```\n{d.diff_stat}\n```")
        if d.diff_excerpt:
            lines.append(f"- Worker diff excerpt:\n```diff\n{d.diff_excerpt}\n```")
        if d.reviewer_returns:
            lines.append("- Reviewer rejections / returns:")
            for rv in d.reviewer_returns:
                lines.append(f"  - Pass {rv['pass_number']} [{rv['kind']}]: {rv['fix']}")
        if not d.passed and d.ci_failure_tail:
            lines.append(f"- Post-merge CI failure traceback:\n```\n{d.ci_failure_tail}\n```")
    return "\n".join(lines)


def _estimate_blast_radius(diff_stat: str) -> tuple[str, str]:
    """Deterministic coarse blast radius estimate from ``git diff --stat`` output."""
    if not diff_stat.strip():
        return "low", "empty diff"
    files = 0
    churn = 0
    m_files = re.search(r"(\d+)\s+files?\s+changed", diff_stat)
    if m_files:
        files = int(m_files.group(1))
    m_ins = re.search(r"(\d+)\s+insertions?\(\+\)", diff_stat)
    if m_ins:
        churn += int(m_ins.group(1))
    m_del = re.search(r"(\d+)\s+deletions?\(-\)", diff_stat)
    if m_del:
        churn += int(m_del.group(1))
    if files >= 8 or churn >= 400:
        return "high", f"{files} files changed, {churn} lines churn"
    if files >= 4 or churn >= 150:
        return "medium", f"{files} files changed, {churn} lines churn"
    return "low", f"{files} files changed, {churn} lines churn"


def _sanitize_slug(raw: str, fallback: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "_", raw.strip().lower()).strip("_")
    return slug[:80] if slug else fallback


def _extract_usage_tokens(res: Any) -> tuple[int, int]:
    usage_attr = getattr(res, "usage", None)
    usage = usage_attr() if callable(usage_attr) else usage_attr
    if usage is None:
        return 0, 0
    return int(getattr(usage, "input_tokens", 0) or 0), int(getattr(usage, "output_tokens", 0) or 0)


def build_reflector_model(cfg: ReflectorModelConfig) -> tuple[OpenAIChatModel, OpenAIChatModelSettings]:
    """Instantiate an OpenAI-compatible PydanticAI model & sampling settings from *cfg*."""
    api_key = os.environ.get(cfg.key_env) if cfg.key_env else None
    provider = OpenAIProvider(base_url=cfg.url, api_key=api_key or "no-key")
    model = OpenAIChatModel(cfg.name, provider=provider)
    settings_kwargs: dict[str, Any] = {
        "temperature": cfg.temperature,
        "max_tokens": cfg.max_tokens,
        "timeout": cfg.timeout,
    }
    if cfg.top_p is not None:
        settings_kwargs["top_p"] = cfg.top_p
    if cfg.reasoning_effort:
        settings_kwargs["extra_body"] = {"reasoning": {"effort": cfg.reasoning_effort}}
    return model, OpenAIChatModelSettings(**settings_kwargs)


def load_reflector_prompt(root: Path, name: Literal["medallion", "ungated"]) -> str:
    """Load the Reflector procedural skill body from ``harness/skills/reflect-<name>/SKILL.md``."""
    catalog = SkillCatalog.load((root / "harness" / "skills").resolve())
    skill = catalog.get(f"reflect-{name}")
    if skill is not None:
        return skill.body
    return MEDALLION_REFLECTOR_SYSTEM if name == "medallion" else UNGATED_REFLECTOR_SYSTEM


def make_ungated_reflector(
    cfg: ReflectorModelConfig,
    *,
    catalog: SkillCatalog | None = None,
    system_prompt: str | None = None,
) -> UngatedReflectorFn:
    """Create the L1 ungated prose lesson extractor backed by *cfg* and pre-hydrated skill injection."""
    model, settings = build_reflector_model(cfg)
    caps = [SkillHydrationCapability(catalog, "Reflector/ungated")] if (catalog is not None and catalog.pushed_for("Reflector/ungated")) else []
    sys_prompt = (
        "Follow your pre-hydrated `reflect-ungated` procedural skill and return structured `UngatedLessonsOutput`."
        if caps and system_prompt is None
        else (system_prompt or UNGATED_REFLECTOR_SYSTEM)
    )
    agent: Agent[None, UngatedLessonsOutput] = Agent(
        model,
        output_type=UngatedLessonsOutput,
        system_prompt=sys_prompt,
        model_settings=settings,
        capabilities=caps,
        retries=3,
    )

    async def _run(
        wave_index: int,
        digests: Sequence[TaskDigest],
        existing_rules: Sequence[str],
    ) -> tuple[UngatedLessonsOutput, int, int]:
        prompt = (
            f"{format_wave_digest(wave_index, digests)}\n\n"
            f"## Current Rulebook ({len(existing_rules)} existing entries)\n"
            + ("\n".join(f"- {r}" for r in existing_rules[-20:]) if existing_rules else "(empty)")
            + "\n\nExtract 1-4 concise new lessons to append to the rulebook."
        )
        for attempt in range(3):
            try:
                res = await agent.run(prompt, usage_limits=UsageLimits(request_limit=4))
                tin, tout = _extract_usage_tokens(res)
                return res.output, tin, tout
            except Exception as exc:
                print(f"[longitudinal:ungated] reflector retry {attempt + 1}/3 on wave {wave_index}: {str(exc)[:140]}", flush=True)
        return UngatedLessonsOutput(), 0, 0

    return _run


def make_medallion_elephant_reflector(
    cfg: ReflectorModelConfig,
    *,
    catalog: SkillCatalog | None = None,
    system_prompt: str | None = None,
) -> MedallionReflectorFn:
    """Create the L3 persistent Elephant Foreman reflector backed by *cfg* and pre-hydrated skill injection."""
    model, settings = build_reflector_model(cfg)
    caps = [SkillHydrationCapability(catalog, "Reflector/foreman")] if (catalog is not None and catalog.pushed_for("Reflector/foreman")) else []
    sys_prompt = (
        "Follow your pre-hydrated `reflect-medallion` procedural skill and return structured `WaveReflectionOutput`."
        if caps and system_prompt is None
        else (system_prompt or MEDALLION_REFLECTOR_SYSTEM)
    )
    agent: Agent[None, WaveReflectionOutput] = Agent(
        model,
        output_type=WaveReflectionOutput,
        system_prompt=sys_prompt,
        model_settings=settings,
        capabilities=caps,
        retries=3,
    )
    rolling_history: list[ModelMessage] = []

    async def _run(
        wave_index: int,
        digests: Sequence[TaskDigest],
        active_conventions: Sequence[dict[str, Any]],
        memory: ElephantMemory,
    ) -> tuple[WaveReflectionOutput, int, int]:
        nonlocal rolling_history
        current_epoch = memory.observed_count + len(digests)
        conv_lines: list[str] = []
        for c in active_conventions:
            until = c.get("valid_until_epoch")
            ttl_str = f"ttl_left={int(until) - current_epoch}" if isinstance(until, int) else "ttl_left=∞"
            conv_lines.append(
                f"- `{c['id']}` [tier={c['tier']}, kind={c['kind']}, check={c['check_kind']}, "
                f"sev={c['severity']}, witnesses={c['witnesses']}, until_epoch={until}, {ttl_str}]: {c['summary']}"
            )
        mem_lines = [
            f"Current epoch (after this wave): {current_epoch} (prior observed tasks: {memory.observed_count})",
            f"Private Foreman patterns (NOT visible to workers): {json.dumps(list(memory.patterns))}",
        ]
        prompt = (
            f"{format_wave_digest(wave_index, digests)}\n\n"
            f"## Elephant Memory (Private to Foreman)\n" + "\n".join(mem_lines) + "\n\n"
            f"## Active Knowledge Base Conventions ({len(conv_lines)})\n"
            + ("\n".join(conv_lines) if conv_lines else "(none)")
            + "\n\nFollow the 4-step Procedure in order: "
            "(1) populate `corroborations` for confirmed/expiring active conventions, "
            "(2) populate `supersede_ids` only if empirically contradicted, "
            "(3) graduate recurring patterns / emit 0-3 new Bronze `proposals`, "
            "(4) update your private `patterns` scratchpad."
        )
        for attempt in range(3):
            try:
                history_slice = trim_history_window(rolling_history, cfg.max_history_messages) if rolling_history else None
                res = await agent.run(
                    prompt,
                    message_history=history_slice,
                    usage_limits=UsageLimits(request_limit=4),
                )
                rolling_history = trim_history_window(list(res.all_messages()), cfg.max_history_messages)
                tin, tout = _extract_usage_tokens(res)
                return res.output, tin, tout
            except Exception as exc:
                print(f"[longitudinal:medallion] reflector retry {attempt + 1}/3 on wave {wave_index}: {str(exc)[:140]}", flush=True)
        return WaveReflectionOutput(), 0, 0

    return _run


async def _list_all_conventions(svc: KnowledgeService) -> list[Entity]:
    out: list[Entity] = []
    offset = 0
    while True:
        batch = await svc.knowledge.find("Convention", ParsedQuery(limit=100, offset=offset))
        out.extend(batch)
        if len(batch) < 100:
            break
        offset += 100
    return out


async def _snapshot_conventions(
    svc: KnowledgeService,
    *,
    current_epoch: int,
    include_inactive: bool = False,
) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for ent in await _list_all_conventions(svc):
        try:
            ver = await svc.knowledge.at("Convention", ent.id)
        except Exception:
            continue
        active = ver.status == "active" and is_epoch_active(ent.properties, current_epoch)
        if not include_inactive and not active:
            continue
        witnesses = await svc.knowledge.neighbours(ent.ref, "grounded_by", incoming=False)
        done_witnesses = [w.id for w in witnesses if w.properties.get("outcome") == "done"]
        rows.append(
            {
                "id": ent.id,
                "tier": ver.tier,
                "status": ver.status,
                "active": active,
                "kind": str(ent.properties.get("kind") or "convention"),
                "severity": str(ent.properties.get("severity") or "medium"),
                "check_kind": str(ent.properties.get("check_kind") or "prose"),
                "summary": str(ent.properties.get("summary") or ""),
                "target_roles": ent.properties.get("target_roles"),
                "created_epoch": ent.properties.get("created_epoch"),
                "valid_until_epoch": ent.properties.get("valid_until_epoch"),
                "grounding": ver.grounding or "",
                "witnesses": len(witnesses),
                "done_witnesses": len(done_witnesses),
                "witness_ids": sorted(w.id for w in witnesses),
            }
        )
    rows.sort(key=lambda r: ({"gold": 0, "silver": 1, "bronze": 2}.get(r["tier"], 9), r["id"]))
    return rows


async def _active_binding_conventions(
    svc: KnowledgeService,
    *,
    current_epoch: int,
) -> list[tuple[Entity, EntityVersion]]:
    out: list[tuple[Entity, EntityVersion]] = []
    for ent in await _list_all_conventions(svc):
        ver = await active_version_at(svc.knowledge, "Convention", ent.id)
        if ver is not None and ver.tier in BINDING_TIERS and is_epoch_active(ent.properties, current_epoch):
            out.append((ent, ver))
    out.sort(key=lambda pair: ({"gold": 0, "silver": 1}.get(pair[1].tier, 9), pair[0].id))
    return out


async def run_longitudinal_eval(
    tasks: Sequence[BenchmarkTask],
    *,
    root: Path,
    out_dir: Path,
    split: str,
    arm: LongitudinalArm,
    worker_entry: Entry,
    reviewer_entry: Entry | None = None,
    extra_entries: Sequence[Entry] = (),
    workshop_overrides: dict[str, Any] | None = None,
    wave_size: int = 4,
    passes: int = 3,
    jobs: int = 4,
    seed_kb: bool = False,
    timeout_per_task: float = 600.0,
    stream: bool = False,
    reflector_config: ReflectorModelConfig | None = None,
    ungated_reflector_fn: UngatedReflectorFn | None = None,
    medallion_reflector_fn: MedallionReflectorFn | None = None,
    wave_executor: WaveExecutorFn | None = None,
    harness_patch_text: str | None = None,
    manifest_extra: dict[str, Any] | None = None,
) -> LongitudinalRunResult:
    """Run *tasks* chronologically in waves of *wave_size* under memory arm *arm*.

    Exports both the standard Meta-Harness archive (``scores.json``,
    ``diagnostics.json``, ``reviews.json``, ``manifest.json``, ``traces/``) and
    ``longitudinal.json`` capturing per-wave trajectories and Medallion / rulebook
    evolution.
    """
    out_dir.mkdir(parents=True, exist_ok=True)
    traces_dir = out_dir / "traces"
    traces_dir.mkdir(parents=True, exist_ok=True)
    waves_root = out_dir / "waves"
    waves_root.mkdir(parents=True, exist_ok=True)

    ontology_path = (root / "ontology.yml").resolve()
    ontology = Ontology.model_validate(yaml.safe_load(ontology_path.read_text(encoding="utf-8")))
    waves = partition_waves(tasks, wave_size)

    ref_cfg = reflector_config or ReflectorModelConfig()
    skill_catalog = SkillCatalog.load((root / "harness" / "skills").resolve())
    if arm == "ungated" and ungated_reflector_fn is None:
        ungated_reflector_fn = make_ungated_reflector(ref_cfg, catalog=skill_catalog)
    elif arm == "medallion" and medallion_reflector_fn is None:
        medallion_reflector_fn = make_medallion_elephant_reflector(ref_cfg, catalog=skill_catalog)

    stream_project_id = "longitudinal-stream"
    kb_dir = out_dir / "longitudinal_kb"
    if kb_dir.exists():
        import shutil

        shutil.rmtree(kb_dir)

    all_enactments: list[EnactmentReport] = []
    all_task_results: list[TaskEvalResult] = []
    wave_metrics_list: list[WaveMetrics] = []
    ungated_rulebook: list[str] = []
    total_ref_in = 0
    total_ref_out = 0
    cumulative_passed = 0
    cumulative_total = 0

    promoter = TypedConventionPromoter(min_prose_sources=2, fast_check_kinds=("test", "gate", "lint"))

    with KnowledgeService.create(kb_dir, ontology) as persistent_svc:
        admin = persistent_svc.administration
        for scope in (
            "Project:read",
            "Component:read",
            "Task:read",
            "Convention:read",
            "Convention:write",
            "knowledge.marks:read",
            "knowledge.marks:write",
        ):
            await admin.grant("reflector", scope)
        for scope in (
            "Project:read",
            "Task:read",
            "Convention:read",
            "Convention:write",
            "knowledge.silver:write",
        ):
            await admin.grant("promoter", scope)

        await persistent_svc.knowledge.put(
            "Project",
            {"project_id": stream_project_id, "name": stream_project_id, "branch": "eval", "task_seq": 0},
        )
        reflector_kb = await persistent_svc.for_role("reflector")
        promoter_kb = await persistent_svc.for_role("promoter")

        bronze_ttl = task_ttl_for(persistent_svc.knowledge, "Convention", "bronze") or 5
        silver_ttl = task_ttl_for(persistent_svc.knowledge, "Convention", "silver") or 15

        for wave_idx, wave_tasks in enumerate(waves, start=1):
            cur_epoch = await current_scope_epoch(persistent_svc.knowledge, project_id=stream_project_id) or 0
            binding_before: list[tuple[Entity, EntityVersion]] = []
            hydrated_before_meta: list[dict[str, Any]] = []
            hydrated_chars_before = 0
            rulebook_snapshot = list(ungated_rulebook)

            if arm == "medallion":
                binding_before = await _active_binding_conventions(persistent_svc, current_epoch=cur_epoch)
                hydrated_before_meta = [
                    {
                        "id": ent.id,
                        "tier": ver.tier,
                        "kind": str(ent.properties.get("kind") or "convention"),
                        "summary": str(ent.properties.get("summary") or ""),
                    }
                    for ent, ver in binding_before
                ]
                hydrated_chars_before = sum(len(m["summary"]) + len(m["id"]) + 28 for m in hydrated_before_meta)
            elif arm == "ungated" and rulebook_snapshot:
                rulebook_text = "\n" + "\n".join(f"  - {item}" for item in rulebook_snapshot)
                hydrated_before_meta = [
                    {
                        "id": "ungated-rulebook",
                        "tier": "silver",
                        "kind": "convention",
                        "summary": f"{len(rulebook_snapshot)} accumulated prose rules ({len(rulebook_text)} chars)",
                    }
                ]
                hydrated_chars_before = len(rulebook_text)

            async def _seed_task_kb(task_svc: KnowledgeService, task: BenchmarkTask) -> None:
                if arm == "stateless":
                    return
                if arm == "ungated":
                    if not rulebook_snapshot:
                        return
                    prose_body = "\n" + "\n".join(f"  - {item}" for item in rulebook_snapshot)
                    await task_svc.knowledge.apply(
                        [
                            Put(
                                type="Convention",
                                properties={
                                    "convention_id": "ungated-rulebook",
                                    "kind": "convention",
                                    "summary": f"Accumulated team rulebook ({len(rulebook_snapshot)} notes):{prose_body}",
                                    "severity": "medium",
                                    "check_kind": "prose",
                                    "target_roles": ["Work/worker", "Work/reviewer"],
                                },
                                tier="silver",
                                authored_by="ungated-rulebook",
                                grounding=Grounding(scheme="manual", summary="ungated append-only prose rulebook"),
                            ),
                            Join(
                                source=Ref(type="Convention", id="ungated-rulebook"),
                                type="applies_to_project",
                                target=Ref(type="Project", id=task.id),
                            ),
                        ]
                    )
                    return

                # Medallion arm: copy active Silver/Gold conventions + current epoch into isolated task KB
                if not binding_before:
                    return
                await task_svc.knowledge.put(
                    "Project",
                    {"project_id": task.id, "name": task.id, "branch": "eval", "task_seq": cur_epoch},
                )
                changes: list[Put | Join] = []
                for ent, ver in binding_before:
                    props = dict(ent.properties)
                    props.setdefault("convention_id", ent.id)
                    changes.append(
                        Put(
                            type="Convention",
                            properties=props,
                            tier=ver.tier,
                            authored_by=ver.authored_by or "promoter",
                            grounding=ver.grounding or Grounding(scheme="manual", summary=f"promoted {ver.tier}"),
                        )
                    )
                    changes.append(
                        Join(
                            source=Ref(type="Convention", id=ent.id),
                            type="applies_to_project",
                            target=Ref(type="Project", id=task.id),
                        )
                    )
                if changes:
                    await task_svc.knowledge.apply(changes)

            wave_dir = waves_root / f"wave-{wave_idx:02d}"
            print(
                f"\n[longitudinal:{arm}] === Wave {wave_idx}/{len(waves)} "
                f"({len(wave_tasks)} tasks, epoch={cur_epoch}, hydrated_chars={hydrated_chars_before}) ===",
                flush=True,
            )

            if wave_executor is not None:
                wave_eval = await wave_executor(
                    wave_tasks,
                    wave_dir,
                    _seed_task_kb if arm != "stateless" else None,
                )
            else:
                wave_eval = await run_eval_with_actor(
                    wave_tasks,
                    root=root,
                    out_dir=wave_dir,
                    split=split,
                    worker_entry=worker_entry,
                    reviewer_entry=reviewer_entry,
                    extra_entries=extra_entries,
                    workshop_overrides=workshop_overrides,
                    passes=passes,
                    jobs=min(jobs, len(wave_tasks)),
                    seed_kb=seed_kb,
                    seed_task_kb=_seed_task_kb if arm != "stateless" else None,
                    timeout_per_task=timeout_per_task,
                    stream=stream,
                    manifest_extra={"wave_index": wave_idx, "longitudinal_arm": arm},
                )

            # Copy per-task traces up to top-level traces/ for standard Meta-Harness archive compatibility.
            wave_traces = wave_dir / "traces"
            if wave_traces.is_dir():
                for tf in wave_traces.glob("*.jsonl"):
                    (traces_dir / tf.name).write_bytes(tf.read_bytes())

            all_enactments.extend(wave_eval.report.enactments)
            all_task_results.extend(wave_eval.tasks)
            wave_passed = sum(1 for r in wave_eval.tasks if r.passed)
            wave_total = len(wave_eval.tasks)
            cumulative_passed += wave_passed
            cumulative_total += wave_total

            digests = build_wave_digest(wave_tasks, wave_eval.tasks, wave_eval.report.enactments)
            proposed_ids: list[str] = []
            corroborated_ids: list[str] = []
            promoted_ids: list[str] = []
            escalated_ids: list[str] = []
            superseded_ids: list[str] = []
            expired_ids: list[str] = []
            ungated_added: list[str] = []
            wave_ref_in = 0
            wave_ref_out = 0
            wave_patterns: list[str] = []

            # Post-wave reflection & Medallion lifecycle
            if arm == "ungated" and ungated_reflector_fn is not None:
                out_lessons, wave_ref_in, wave_ref_out = await ungated_reflector_fn(wave_idx, digests, ungated_rulebook)
                total_ref_in += wave_ref_in
                total_ref_out += wave_ref_out
                for lesson in out_lessons.lessons:
                    cleaned = " ".join(lesson.split()).strip()
                    if cleaned:
                        entry_line = f"[wave {wave_idx}] {cleaned[:320]}"
                        ungated_rulebook.append(entry_line)
                        ungated_added.append(entry_line)
                print(
                    f"[longitudinal:ungated] wave {wave_idx}: +{len(ungated_added)} rules "
                    f"(total={len(ungated_rulebook)}, ref_tok={wave_ref_in}/{wave_ref_out})",
                    flush=True,
                )

            elif arm == "medallion" and medallion_reflector_fn is not None:
                # 1. Persist finished wave Tasks with objective outcomes & blast radius into persistent KB.
                task_changes: list[Put | Join] = []
                wave_task_ids = {t.id for t in wave_tasks}
                passed_task_ids = [r.task_id for r in wave_eval.tasks if r.passed]
                wave_had_ci_failure = any(not r.passed for r in wave_eval.tasks)
                task_by_id = {t.id: t for t in wave_tasks}
                for res in wave_eval.tasks:
                    t = task_by_id.get(res.task_id)
                    blast_rad, blast_rsn = _estimate_blast_radius(res.diff_stat)
                    task_changes.append(
                        Put(
                            type="Task",
                            properties={
                                "task_id": res.task_id,
                                "title": t.title if t is not None else res.task_id,
                                "brief": (t.brief[:500] if t is not None else ""),
                                "attempt": res.passes,
                                "outcome": "done" if res.passed else "not_done",
                                "blast_radius": blast_rad,
                                "blast_reason": blast_rsn,
                                "tokens_used": res.tokens_in + res.tokens_out,
                            },
                        )
                    )
                    task_changes.append(
                        Join(
                            source=Ref(type="Task", id=res.task_id),
                            type="of_project",
                            target=Ref(type="Project", id=stream_project_id),
                        )
                    )
                if task_changes:
                    await persistent_svc.knowledge.apply(task_changes)

                # 2. Run persistent Elephant Reflector over leak-free Wave Digest.
                memory = ElephantMemory.from_mark(await reflector_kb.mark("reflector:foreman"))
                active_snapshot = await _snapshot_conventions(persistent_svc, current_epoch=cur_epoch, include_inactive=False)
                active_by_id = {c["id"]: c for c in active_snapshot}

                ref_out, wave_ref_in, wave_ref_out = await medallion_reflector_fn(
                    wave_idx,
                    digests,
                    active_snapshot,
                    memory,
                )
                total_ref_in += wave_ref_in
                total_ref_out += wave_ref_out

                # 3. Apply Bronze-only proposals via reflector_kb (never downgrading active Silver/Gold!).
                bronze_changes: list[Put | Join] = []
                refresh_silver_ids: set[str] = set()
                for idx_p, prop in enumerate(ref_out.proposals[:4], start=1):
                    cid = _sanitize_slug(prop.convention_id, f"wave{wave_idx}_conv_{idx_p}")
                    witnesses = [tid for tid in prop.witness_task_ids if tid in wave_task_ids]
                    if not witnesses:
                        witnesses = passed_task_ids[:1] if passed_task_ids else [wave_tasks[0].id]

                    existing_info = active_by_id.get(cid)
                    if existing_info is not None and existing_info["tier"] in ("silver", "gold"):
                        # Route duplicate proposal on active Silver/Gold to corroboration + TTL refresh
                        for tid in witnesses:
                            bronze_changes.append(
                                Join(source=Ref(type="Convention", id=cid), type="grounded_by", target=Ref(type="Task", id=tid))
                            )
                        corroborated_ids.append(cid)
                        if existing_info["tier"] == "silver":
                            refresh_silver_ids.add(cid)
                        continue

                    roles = [r for r in prop.target_roles if r in ("Work/worker", "Work/reviewer")] or ["Work/worker", "Work/reviewer"]
                    bronze_changes.append(
                        Put(
                            type="Convention",
                            properties={
                                "convention_id": cid,
                                "kind": prop.kind,
                                "summary": " ".join(prop.summary.split()).strip()[:260],
                                "source": f"wave-{wave_idx}",
                                "severity": prop.severity,
                                "check_kind": prop.check_kind,
                                "target_roles": roles,
                                "created_epoch": cur_epoch,
                                "valid_until_epoch": cur_epoch + len(wave_tasks) + bronze_ttl,
                            },
                            tier="bronze",
                            authored_by="reflector",
                        )
                    )
                    bronze_changes.append(
                        Join(
                            source=Ref(type="Convention", id=cid),
                            type="applies_to_project",
                            target=Ref(type="Project", id=stream_project_id),
                        )
                    )
                    for tid in witnesses:
                        bronze_changes.append(
                            Join(source=Ref(type="Convention", id=cid), type="grounded_by", target=Ref(type="Task", id=tid))
                        )
                    proposed_ids.append(cid)

                # 4. Apply explicit corroborations on existing active Bronze or Silver conventions.
                for corr in ref_out.corroborations:
                    cid = _sanitize_slug(corr.convention_id, "")
                    if not cid or cid not in active_by_id:
                        continue
                    witnesses = [tid for tid in corr.witness_task_ids if tid in wave_task_ids]
                    if not witnesses:
                        witnesses = passed_task_ids[:1] if passed_task_ids else [wave_tasks[0].id]
                    for tid in witnesses:
                        bronze_changes.append(
                            Join(source=Ref(type="Convention", id=cid), type="grounded_by", target=Ref(type="Task", id=tid))
                        )
                    if cid not in corroborated_ids:
                        corroborated_ids.append(cid)
                    if active_by_id[cid]["tier"] == "silver":
                        refresh_silver_ids.add(cid)

                # Update ElephantMemory mark atomically alongside Bronze writes.
                new_recent = (
                    *memory.recent,
                    *[
                        {
                            "wave": wave_idx,
                            "task_id": d.task_id,
                            "passed": d.passed,
                            "passes": d.passes,
                            "returns": len(d.reviewer_returns),
                        }
                        for d in digests
                    ],
                )[-16:]
                wave_patterns = [str(p).strip()[:200] for p in ref_out.patterns if str(p).strip()][-8:]
                new_memory = ElephantMemory(
                    observed_count=memory.observed_count + len(digests),
                    recent=new_recent,
                    patterns=tuple(wave_patterns or memory.patterns),
                )
                await reflector_kb.apply(bronze_changes, mark=("reflector:foreman", new_memory.to_mark()))

                # Refresh TTL for corroborated active Silver conventions via promoter_kb.
                for cid in sorted(refresh_silver_ids):
                    try:
                        ent = await persistent_svc.knowledge.get("Convention", cid)
                        ver = await persistent_svc.knowledge.at("Convention", cid)
                        if ver.status == "active" and ver.tier == "silver":
                            await promoter_kb.apply(
                                [
                                    Put(
                                        type="Convention",
                                        properties={**ent.properties, "valid_until_epoch": cur_epoch + len(wave_tasks) + silver_ttl},
                                        tier="silver",
                                        authored_by="promoter",
                                        grounding=ver.grounding or Grounding(scheme="manual", summary=f"corroborated wave-{wave_idx}"),
                                    )
                                ]
                            )
                    except Exception:
                        pass

                # 5. Symmetric revocation gate for superseded Silver conventions (Gold immunity enforced).
                for old_raw in ref_out.supersede_ids:
                    old_id = _sanitize_slug(old_raw, "")
                    if not old_id:
                        continue
                    try:
                        ov = await persistent_svc.knowledge.at("Convention", old_id)
                        if ov.status != "active" or ov.tier == "gold":
                            continue
                        if ov.tier == "silver" and not (wave_had_ci_failure or len(passed_task_ids) >= 2):
                            continue
                        await promoter_kb.revoke(
                            "Convention",
                            old_id,
                            actor="promoter",
                            reason=f"superseded at wave {wave_idx}",
                        )
                        superseded_ids.append(old_id)
                    except Exception:
                        pass

                # 6. Run Kindling's TypedConventionPromoter over all active Bronze conventions.
                for ent in await _list_all_conventions(persistent_svc):
                    ver = await active_version_at(persistent_svc.knowledge, "Convention", ent.id)
                    if ver is None or ver.tier != "bronze":
                        continue
                    witnesses = await persistent_svc.knowledge.neighbours(ent.ref, "grounded_by", incoming=False)
                    kind = str(ent.properties.get("kind") or "convention").strip().lower()
                    signal_refs = (
                        [w.ref for w in witnesses]
                        if kind == "pitfall"
                        else [w.ref for w in witnesses if w.properties.get("outcome") == "done"]
                    )
                    decision, _ = await evaluate_and_apply(
                        promoter_kb,
                        ent.ref,
                        promoter,
                        actor="promoter",
                        signals={"refs": signal_refs},
                    )
                    if decision.action == "promote":
                        promoted_ids.append(ent.id)
                        cur_ent = await persistent_svc.knowledge.get("Convention", ent.id)
                        await promoter_kb.apply(
                            [
                                Put(
                                    type="Convention",
                                    properties={
                                        **cur_ent.properties,
                                        "valid_until_epoch": cur_epoch + len(wave_tasks) + silver_ttl,
                                    },
                                    tier="silver",
                                    authored_by="promoter",
                                    grounding=decision.grounding,
                                )
                            ]
                        )
                    elif decision.action == "escalate" and decision.target_tier == "gold":
                        escalated_ids.append(ent.id)
                        cur_ent = await persistent_svc.knowledge.get("Convention", ent.id)
                        gold_props = {k: v for k, v in cur_ent.properties.items() if k != "valid_until_epoch"}
                        await persistent_svc.knowledge.apply(
                            [
                                Put(
                                    type="Convention",
                                    properties=gold_props,
                                    tier="gold",
                                    authored_by="operator:escalated",
                                    grounding=decision.grounding,
                                )
                            ]
                        )

                # 7. Advance task-throughput epoch by len(wave_tasks) and sweep expired Bronze/Silver.
                for _ in wave_tasks:
                    await advance_task_epoch(persistent_svc.knowledge, project_id=stream_project_id)

                def _on_expiry_escalate(ent: Entity, _ver: EntityVersion, _ep: int) -> None:
                    if ent.id not in escalated_ids:
                        escalated_ids.append(ent.id)

                sweep_res = await sweep_expired_epochs(
                    persistent_svc.knowledge,
                    entity_types=("Convention",),
                    actor="epoch-sweeper",
                    on_escalate=_on_expiry_escalate,
                )
                expired_ids.extend(r.id for r in sweep_res.expired)

                print(
                    f"[longitudinal:medallion] wave {wave_idx}: pass={wave_passed}/{wave_total} "
                    f"(cum={cumulative_passed}/{cumulative_total}) proposed={len(proposed_ids)} "
                    f"corroborated={len(corroborated_ids)} promoted={len(promoted_ids)} "
                    f"escalated={len(escalated_ids)} expired={len(expired_ids)} "
                    f"ref_tok={wave_ref_in}/{wave_ref_out}",
                    flush=True,
                )

            epoch_after = await current_scope_epoch(persistent_svc.knowledge, project_id=stream_project_id) or 0
            after_snap = (
                await _snapshot_conventions(persistent_svc, current_epoch=epoch_after, include_inactive=False)
                if arm == "medallion"
                else []
            )
            wave_metrics_list.append(
                WaveMetrics(
                    wave_index=wave_idx,
                    task_ids=[t.id for t in wave_tasks],
                    epoch_before=cur_epoch,
                    epoch_after=epoch_after,
                    wave_passed=wave_passed,
                    wave_total=wave_total,
                    wave_pass_rate=round(wave_passed / wave_total, 4) if wave_total else 0.0,
                    cumulative_passed=cumulative_passed,
                    cumulative_total=cumulative_total,
                    cumulative_pass_rate=round(cumulative_passed / cumulative_total, 4) if cumulative_total else 0.0,
                    hydrated_conventions_before=hydrated_before_meta,
                    hydrated_chars_before=hydrated_chars_before,
                    ungated_rule_count_before=len(rulebook_snapshot),
                    active_bronze_after=sum(1 for c in after_snap if c["tier"] == "bronze"),
                    active_silver_after=sum(1 for c in after_snap if c["tier"] == "silver"),
                    active_gold_after=sum(1 for c in after_snap if c["tier"] == "gold"),
                    proposed_ids=proposed_ids,
                    corroborated_ids=corroborated_ids,
                    promoted_ids=promoted_ids,
                    escalated_ids=escalated_ids,
                    superseded_ids=superseded_ids,
                    expired_ids=expired_ids,
                    ungated_added=ungated_added,
                    reflector_tokens_in=wave_ref_in,
                    reflector_tokens_out=wave_ref_out,
                    patterns=wave_patterns,
                )
            )

            # Write progressive longitudinal.json after every wave so crashes or live checks have full telemetry!
            final_convs_now = (
                await _snapshot_conventions(persistent_svc, current_epoch=epoch_after, include_inactive=True)
                if arm == "medallion"
                else []
            )
            _write_longitudinal_json(
                out_dir / "longitudinal.json",
                arm=arm,
                wave_size=wave_size,
                ref_cfg=ref_cfg,
                waves=wave_metrics_list,
                reflector_tokens_in=total_ref_in,
                reflector_tokens_out=total_ref_out,
                final_conventions=final_convs_now,
                ungated_rulebook=ungated_rulebook,
            )

        final_epoch = await current_scope_epoch(persistent_svc.knowledge, project_id=stream_project_id) or 0
        final_conventions = (
            await _snapshot_conventions(persistent_svc, current_epoch=final_epoch, include_inactive=True)
            if arm == "medallion"
            else []
        )

    report = summarize_enactments(all_enactments)
    passed_count = sum(1 for r in all_task_results if r.passed)
    pass_rate = round(passed_count / len(all_task_results), 4) if all_task_results else 0.0
    scores_doc = {
        "split": split,
        "mode": "longitudinal",
        "arm": arm,
        "wave_size": wave_size,
        "total": len(all_task_results),
        "passed": passed_count,
        "pass_rate": pass_rate,
        "pass1_take_rate": report.overall.pass1_take_rate,
        "convergence_rate": report.overall.convergence_rate,
        "parked_enactments": report.overall.parked_enactments,
        "avg_tokens_in": report.overall.avg_tokens_in,
        "avg_tokens_out": report.overall.avg_tokens_out,
        "reflector_tokens_in": total_ref_in,
        "reflector_tokens_out": total_ref_out,
        "tasks": [asdict(r) for r in all_task_results],
    }
    manifest_doc = {
        "split": split,
        "mode": "longitudinal",
        "arm": arm,
        "wave_size": wave_size,
        "jobs": jobs,
        "passes": passes,
        "task_ids": [t.id for w in waves for t in w],
        "reflector": ref_cfg.model_dump() if arm != "stateless" else None,
        "created_at": time.time(),
        **_collect_provenance(root, [worker_entry, reviewer_entry]),
        **(manifest_extra or {}),
    }
    export_archive(
        out_dir,
        log=None,
        trajectories=None,
        report=report,
        scores=scores_doc,
        manifest=manifest_doc,
        harness_patch=harness_patch_text,
    )
    _write_longitudinal_json(
        out_dir / "longitudinal.json",
        arm=arm,
        wave_size=wave_size,
        ref_cfg=ref_cfg,
        waves=wave_metrics_list,
        reflector_tokens_in=total_ref_in,
        reflector_tokens_out=total_ref_out,
        final_conventions=final_conventions,
        ungated_rulebook=ungated_rulebook,
    )

    eval_result = EvalRunResult(
        iteration_dir=out_dir,
        split=split,
        total=len(all_task_results),
        passed=passed_count,
        pass_rate=pass_rate,
        tasks=all_task_results,
        report=report,
    )
    return LongitudinalRunResult(
        eval_result=eval_result,
        arm=arm,
        wave_size=wave_size,
        waves=wave_metrics_list,
        reflector_tokens_in=total_ref_in,
        reflector_tokens_out=total_ref_out,
        final_conventions=final_conventions,
        ungated_rulebook=ungated_rulebook,
    )


def _write_longitudinal_json(
    path: Path,
    *,
    arm: LongitudinalArm,
    wave_size: int,
    ref_cfg: ReflectorModelConfig,
    waves: Sequence[WaveMetrics],
    reflector_tokens_in: int,
    reflector_tokens_out: int,
    final_conventions: Sequence[dict[str, Any]],
    ungated_rulebook: Sequence[str],
) -> None:
    doc = {
        "arm": arm,
        "wave_size": wave_size,
        "total_waves": len(waves),
        "reflector": ref_cfg.model_dump() if arm != "stateless" else None,
        "reflector_tokens_in": reflector_tokens_in,
        "reflector_tokens_out": reflector_tokens_out,
        "waves": [asdict(w) for w in waves],
        "final_conventions": list(final_conventions),
        "ungated_rulebook": list(ungated_rulebook),
    }
    path.write_text(json.dumps(doc, indent=2, sort_keys=True), encoding="utf-8")


def format_longitudinal_result(result: LongitudinalRunResult) -> str:
    """Render a concise wave-by-wave terminal summary of a ``LongitudinalRunResult``."""
    ev = result.eval_result
    lines = [
        f"Longitudinal archive: {ev.iteration_dir}",
        f"Arm: {result.arm}  Wave size: {result.wave_size}  Passed: {ev.passed}/{ev.total} ({ev.pass_rate * 100:.1f}%)",
        f"Reflector tokens: {result.reflector_tokens_in} in / {result.reflector_tokens_out} out",
        "",
        "Wave  Tasks  Pass      Cum       HydChars  B/S/G   Prom/Exp",
    ]
    for w in result.waves:
        lines.append(
            f"  {w.wave_index:2d}     {w.wave_total:2d}  "
            f"{w.wave_passed:2d}/{w.wave_total:<2d} ({w.wave_pass_rate * 100:4.0f}%)  "
            f"{w.cumulative_passed:2d}/{w.cumulative_total:<2d} ({w.cumulative_pass_rate * 100:4.0f}%)  "
            f"{w.hydrated_chars_before:8d}  "
            f"{w.active_bronze_after}/{w.active_silver_after}/{w.active_gold_after:2d}   "
            f"+{len(w.promoted_ids)}/-{len(w.expired_ids)}"
        )
    return "\n".join(lines)


__all__ = [
    "CorroborationItem",
    "LongitudinalArm",
    "LongitudinalRunResult",
    "ProposedConvention",
    "ReflectorModelConfig",
    "TaskDigest",
    "UngatedLessonsOutput",
    "WaveMetrics",
    "WaveReflectionOutput",
    "build_reflector_model",
    "build_wave_digest",
    "format_longitudinal_result",
    "format_wave_digest",
    "make_medallion_elephant_reflector",
    "make_ungated_reflector",
    "order_chronologically",
    "partition_waves",
    "run_longitudinal_eval",
]
