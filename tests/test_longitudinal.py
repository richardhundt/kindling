"""Unit tests for wave-based chronological longitudinal evaluation (L0/L1/L3)."""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from firebox import Entry
from tinderbox.knowledge import Ontology, Ref
from tinderbox.service import KnowledgeService
import yaml

from kindling.eval.diagnostics import (
    EnactmentReport,
    RejectedReview,
    summarize_enactments,
)
from kindling.eval.longitudinal import (
    CorroborationItem,
    ProposedConvention,
    ReflectorModelConfig,
    TaskDigest,
    UngatedLessonsOutput,
    WaveReflectionOutput,
    build_wave_digest,
    format_wave_digest,
    order_chronologically,
    partition_waves,
    run_longitudinal_eval,
)
from kindling.eval.runner import BenchmarkTask, EvalRunResult, TaskEvalResult
from kindling.hydration import hydrate_task_context
from kindling.reflector import ElephantMemory

ROOT = Path(__file__).resolve().parents[1]


def _make_task(
    task_id: str,
    *,
    created_at: str | None = None,
    test_patch: str | None = None,
    gold_patch: str | None = None,
    test_files: list[str] | None = None,
) -> BenchmarkTask:
    return BenchmarkTask(
        id=task_id,
        split="train",
        repo=".",
        base_commit="deadbeef",
        title=f"Fix {task_id}",
        brief=f"Brief for {task_id}",
        test_cmd="pytest -q",
        created_at=created_at,
        test_patch=test_patch,
        gold_patch=gold_patch,
        test_files=test_files or [],
    )


def test_order_and_partition_chronologically() -> None:
    tasks = [
        _make_task("t3", created_at="2023-03-01T00:00:00Z"),
        _make_task("t1", created_at="2022-05-01T00:00:00Z"),
        _make_task("t2", created_at="2022-09-01T00:00:00Z"),
        _make_task("t5", created_at="2023-05-01T00:00:00Z"),
        _make_task("t4", created_at="2023-04-01T00:00:00Z"),
    ]
    ordered = order_chronologically(tasks)
    assert [t.id for t in ordered] == ["t1", "t2", "t3", "t4", "t5"]
    waves = partition_waves(tasks, wave_size=2)
    assert [[t.id for t in w] for w in waves] == [["t1", "t2"], ["t3", "t4"], ["t5"]]


def test_wave_digest_zero_benchmark_leakage() -> None:
    secret_test = "HIDDEN_TEST_PATCH_SENTINEL_999"
    secret_gold = "HIDDEN_GOLD_PATCH_SENTINEL_888"
    secret_file = "tests/secret_hidden_test_file_777.py"
    task = _make_task(
        "t1",
        test_patch=f"--- a/tests/x.py\n+++ b/tests/x.py\n+{secret_test}\n",
        gold_patch=f"--- a/app.py\n+++ b/app.py\n+{secret_gold}\n",
        test_files=[secret_file],
    )
    res = TaskEvalResult(
        task_id="t1",
        split="train",
        passed=False,
        returncode=1,
        grade_duration_s=1.2,
        enactment_outcome="done",
        passes=2,
        diff_stat=" app.py | 4 ++--\n 1 file changed, 2 insertions(+), 2 deletions(-)",
        diff_patch="--- a/app.py\n+++ b/app.py\n-return 1\n+return 2\n",
        grade_stdout_tail="AssertionError: expected 3 != 2",
    )
    rep = EnactmentReport(
        task_id="t1",
        protocol="Work",
        outcome="done",
        passes=2,
        pass1_taken=False,
        final_check_passed=True,
        rejected_reviews=[
            RejectedReview(
                task_id="t1",
                pass_id="t1.p1",
                pass_number=1,
                role="Work/reviewer",
                kind="Return",
                check_passed=True,
                fix_or_reason="Missing edge case for None input",
            )
        ],
    )
    digests = build_wave_digest([task], [res], [rep])
    rendered = format_wave_digest(1, digests)

    # Factory-observable artifacts ARE present
    assert "app.py | 4 ++--" in rendered
    assert "+return 2" in rendered
    assert "Missing edge case for None input" in rendered
    assert "AssertionError: expected 3 != 2" in rendered
    # Hidden benchmark fields MUST NEVER appear
    assert secret_test not in rendered
    assert secret_gold not in rendered
    assert secret_file not in rendered


@pytest.mark.asyncio
async def test_ungated_arm_accumulates_and_hydrates_verbatim(tmp_path: Path) -> None:
    ontology = Ontology.model_validate(yaml.safe_load((ROOT / "ontology.yml").read_text(encoding="utf-8")))
    tasks = [_make_task(f"t{i}", created_at=f"2023-01-0{i}T00:00:00Z") for i in range(1, 5)]
    hydrated_by_task: dict[str, str] = {}

    async def _fake_wave_executor(
        wave_tasks: Sequence[BenchmarkTask],
        wave_dir: Path,
        seed_fn: Callable[[KnowledgeService, BenchmarkTask], Awaitable[None]] | None,
    ) -> EvalRunResult:
        results: list[TaskEvalResult] = []
        enactments: list[EnactmentReport] = []
        for t in wave_tasks:
            with KnowledgeService.create(wave_dir / f"kb-{t.id}", ontology) as svc:
                await svc.knowledge.put("Project", {"project_id": t.id, "name": t.id, "branch": "eval"})
                await svc.knowledge.put("Task", {"task_id": t.id, "title": t.title, "brief": t.brief})
                await svc.knowledge.link(Ref(type="Task", id=t.id), "of_project", Ref(type="Project", id=t.id))
                if seed_fn is not None:
                    await seed_fn(svc, t)
                hydrated_by_task[t.id] = await hydrate_task_context(svc.knowledge, t.id, project_id=t.id, role="Work/worker")
            results.append(TaskEvalResult(task_id=t.id, split="train", passed=True, returncode=0, grade_duration_s=0.1, enactment_outcome="done", passes=1))
            enactments.append(EnactmentReport(task_id=t.id, protocol="Work", outcome="done", passes=1, pass1_taken=True, final_check_passed=True))
        return EvalRunResult(
            iteration_dir=wave_dir,
            split="train",
            total=len(results),
            passed=len(results),
            pass_rate=1.0,
            tasks=results,
            report=summarize_enactments(enactments),
        )

    async def _fake_ungated(wave_idx: int, _digests: Sequence[TaskDigest], _existing: Sequence[str]) -> tuple[UngatedLessonsOutput, int, int]:
        return UngatedLessonsOutput(lessons=[f"Always follow ungated lesson from wave {wave_idx}."]), 100, 30

    dummy_worker = Entry(id="worker-agent", name="agent", config={"role": "Work/worker", "model": "stub"})
    res = await run_longitudinal_eval(
        tasks,
        root=ROOT,
        out_dir=tmp_path / "ungated-out",
        split="train",
        arm="ungated",
        worker_entry=dummy_worker,
        wave_size=2,
        ungated_reflector_fn=_fake_ungated,
        wave_executor=_fake_wave_executor,
    )

    assert res.arm == "ungated"
    assert len(res.waves) == 2
    assert len(res.ungated_rulebook) == 2
    # Wave 1 tasks had empty rulebook; Wave 2 tasks received Wave 1's ungated lesson verbatim
    assert hydrated_by_task["t1"] == ""
    assert "Always follow ungated lesson from wave 1." in hydrated_by_task["t3"]
    assert res.waves[1].ungated_rule_count_before == 1
    assert (tmp_path / "ungated-out" / "longitudinal.json").is_file()


@pytest.mark.asyncio
async def test_medallion_arm_typed_promotion_corroboration_ttl_and_elephant(tmp_path: Path) -> None:
    ontology = Ontology.model_validate(yaml.safe_load((ROOT / "ontology.yml").read_text(encoding="utf-8")))
    # 20 tasks in 5 waves of 4 so we exercise:
    # - Wave 1: 1-shot test rule -> Silver; 1-shot prose rule -> stays Bronze; fail-only rule -> stays Bronze
    # - Wave 2: prose rule corroborated on second passing task -> promotes to Silver!
    # - Waves 3-5: task_seq advances past silver_ttl_tasks=15 -> uncorroborated Wave-1 Silver expires!
    tasks = [_make_task(f"t{i:02d}", created_at=f"2023-01-{i:02d}T00:00:00Z") for i in range(1, 21)]
    hydrated_by_task: dict[str, str] = {}
    observed_counts: list[int] = []

    async def _fake_wave_executor(
        wave_tasks: Sequence[BenchmarkTask],
        wave_dir: Path,
        seed_fn: Callable[[KnowledgeService, BenchmarkTask], Awaitable[None]] | None,
    ) -> EvalRunResult:
        results: list[TaskEvalResult] = []
        enactments: list[EnactmentReport] = []
        for t in wave_tasks:
            with KnowledgeService.create(wave_dir / f"kb-{t.id}", ontology) as svc:
                await svc.knowledge.put("Project", {"project_id": t.id, "name": t.id, "branch": "eval"})
                await svc.knowledge.put("Task", {"task_id": t.id, "title": t.title, "brief": t.brief})
                await svc.knowledge.link(Ref(type="Task", id=t.id), "of_project", Ref(type="Project", id=t.id))
                if seed_fn is not None:
                    await seed_fn(svc, t)
                hydrated_by_task[t.id] = await hydrate_task_context(svc.knowledge, t.id, project_id=t.id, role="Work/worker")
            passed = t.id != "t04"  # t04 fails CI
            results.append(TaskEvalResult(task_id=t.id, split="train", passed=passed, returncode=0 if passed else 1, grade_duration_s=0.1, enactment_outcome="done", passes=1))
            enactments.append(EnactmentReport(task_id=t.id, protocol="Work", outcome="done", passes=1, pass1_taken=True, final_check_passed=True))
        return EvalRunResult(
            iteration_dir=wave_dir,
            split="train",
            total=len(results),
            passed=sum(1 for r in results if r.passed),
            pass_rate=sum(1 for r in results if r.passed) / len(results),
            tasks=results,
            report=summarize_enactments(enactments),
        )

    async def _fake_medallion(
        wave_idx: int,
        _digests: Sequence[TaskDigest],
        _active: Sequence[dict[str, Any]],
        memory: ElephantMemory,
    ) -> tuple[WaveReflectionOutput, int, int]:
        observed_counts.append(memory.observed_count)
        if wave_idx == 1:
            return (
                WaveReflectionOutput(
                    proposals=[
                        ProposedConvention(
                            convention_id="django_sqlite_test_flag",
                            kind="convention",
                            summary="Always pass --settings=test_sqlite --parallel 1 to tests/runtests.py.",
                            severity="medium",
                            check_kind="test",
                            witness_task_ids=["t01"],
                        ),
                        ProposedConvention(
                            convention_id="check_sibling_backends",
                            kind="pitfall",
                            summary="Inspect sibling database backends when modifying schema editors.",
                            severity="medium",
                            check_kind="prose",
                            witness_task_ids=["t02"],
                        ),
                        ProposedConvention(
                            convention_id="unverified_fail_guess",
                            kind="pitfall",
                            summary="Speculative guess from a failed task.",
                            severity="low",
                            check_kind="test",
                            witness_task_ids=["t04"],
                        ),
                    ],
                    patterns=["sqlite flag confirmed on wave 1"],
                ),
                200,
                80,
            )
        if wave_idx == 2:
            # Corroborate the prose convention on a second passing task -> triggers Bronze -> Silver!
            return (
                WaveReflectionOutput(
                    corroborations=[
                        CorroborationItem(
                            convention_id="check_sibling_backends",
                            witness_task_ids=["t05"],
                            reason="Confirmed again on t05",
                        )
                    ],
                    patterns=["sqlite flag confirmed on wave 1", "sibling backend pitfall corroborated"],
                ),
                180,
                60,
            )
        return WaveReflectionOutput(patterns=list(memory.patterns)), 120, 30

    dummy_worker = Entry(id="worker-agent", name="agent", config={"role": "Work/worker", "model": "stub"})
    res = await run_longitudinal_eval(
        tasks,
        root=ROOT,
        out_dir=tmp_path / "medallion-out",
        split="train",
        arm="medallion",
        worker_entry=dummy_worker,
        wave_size=4,
        reflector_config=ReflectorModelConfig(name="stub", temperature=1.0, top_p=1.0),
        medallion_reflector_fn=_fake_medallion,
        wave_executor=_fake_wave_executor,
    )

    # Elephant memory observed_count climbs monotonically (0, 4, 8, 12, 16)
    assert observed_counts == [0, 4, 8, 12, 16]

    # Wave 1 promoted ONLY `django_sqlite_test_flag` (1-shot test + done witness).
    # `check_sibling_backends` (prose, 1 witness) and `unverified_fail_guess` (fail-only witness) stayed Bronze!
    assert res.waves[0].promoted_ids == ["django_sqlite_test_flag"]
    assert "django_sqlite_test_flag" in hydrated_by_task["t05"]
    assert "check_sibling_backends" not in hydrated_by_task["t05"]
    assert "unverified_fail_guess" not in hydrated_by_task["t05"]

    # Wave 2 corroborated `check_sibling_backends` on t05 -> promoted to Silver and hydrated into Wave 3!
    assert res.waves[1].promoted_ids == ["check_sibling_backends"]
    assert "check_sibling_backends" in hydrated_by_task["t09"]
    assert "unverified_fail_guess" not in hydrated_by_task["t09"]

    # By Wave 5 (epoch=20), uncorroborated `django_sqlite_test_flag` (valid_until_epoch=19)
    # and uncorroborated `unverified_fail_guess` (valid_until_epoch=16) both expired!
    all_expired = [cid for w in res.waves for cid in w.expired_ids]
    assert "unverified_fail_guess" in all_expired
    assert "django_sqlite_test_flag" in all_expired

    doc = json.loads((tmp_path / "medallion-out" / "longitudinal.json").read_text(encoding="utf-8"))
    assert doc["arm"] == "medallion"
    assert doc["total_waves"] == 5
    assert doc["reflector_tokens_in"] == 200 + 180 + 120 * 3


@pytest.mark.asyncio
async def test_corroborated_pitfall_promotes_on_second_failure_witness_and_prompt_loads(tmp_path: Path) -> None:
    from kindling.eval.longitudinal import load_reflector_prompt

    med_prompt = load_reflector_prompt(ROOT, "medallion")
    assert "# Procedure" in med_prompt
    assert "Workers and Reviewers NEVER see `patterns`" in med_prompt

    ontology = Ontology.model_validate(yaml.safe_load((ROOT / "ontology.yml").read_text(encoding="utf-8")))
    tasks = [_make_task(f"f{i:02d}", created_at=f"2023-02-{i:02d}T00:00:00Z") for i in range(1, 7)]
    hydrated_by_task: dict[str, str] = {}

    async def _fake_wave_executor(
        wave_tasks: Sequence[BenchmarkTask],
        wave_dir: Path,
        seed_fn: Callable[[KnowledgeService, BenchmarkTask], Awaitable[None]] | None,
    ) -> EvalRunResult:
        results: list[TaskEvalResult] = []
        enactments: list[EnactmentReport] = []
        for t in wave_tasks:
            with KnowledgeService.create(wave_dir / f"kb-{t.id}", ontology) as svc:
                await svc.knowledge.put("Project", {"project_id": t.id, "name": t.id, "branch": "eval"})
                await svc.knowledge.put("Task", {"task_id": t.id, "title": t.title, "brief": t.brief})
                await svc.knowledge.link(Ref(type="Task", id=t.id), "of_project", Ref(type="Project", id=t.id))
                if seed_fn is not None:
                    await seed_fn(svc, t)
                hydrated_by_task[t.id] = await hydrate_task_context(svc.knowledge, t.id, project_id=t.id, role="Work/worker")
            results.append(TaskEvalResult(task_id=t.id, split="train", passed=False, returncode=1, grade_duration_s=0.1, enactment_outcome="done", passes=1))
            enactments.append(EnactmentReport(task_id=t.id, protocol="Work", outcome="done", passes=1, pass1_taken=True, final_check_passed=True))
        return EvalRunResult(
            iteration_dir=wave_dir,
            split="train",
            total=len(results),
            passed=0,
            pass_rate=0.0,
            tasks=results,
            report=summarize_enactments(enactments),
        )

    async def _fake_medallion(
        wave_idx: int,
        _digests: Sequence[TaskDigest],
        _active: Sequence[dict[str, Any]],
        _memory: ElephantMemory,
    ) -> tuple[WaveReflectionOutput, int, int]:
        if wave_idx == 1:
            return (
                WaveReflectionOutput(
                    proposals=[
                        ProposedConvention(
                            convention_id="run_adjacent_test_modules",
                            kind="pitfall",
                            summary="Always run adjacent test modules touching the modified helper before submitting.",
                            severity="medium",
                            check_kind="prose",
                            witness_task_ids=["f01"],
                        )
                    ]
                ),
                100,
                40,
            )
        if wave_idx == 2:
            return (
                WaveReflectionOutput(
                    corroborations=[
                        CorroborationItem(
                            convention_id="run_adjacent_test_modules",
                            witness_task_ids=["f03"],
                            reason="Recurred on f03",
                        )
                    ]
                ),
                100,
                40,
            )
        return WaveReflectionOutput(), 50, 20

    dummy_worker = Entry(id="worker-agent", name="agent", config={"role": "Work/worker", "model": "stub"})
    res = await run_longitudinal_eval(
        tasks,
        root=ROOT,
        out_dir=tmp_path / "pitfall-out",
        split="train",
        arm="medallion",
        worker_entry=dummy_worker,
        wave_size=2,
        medallion_reflector_fn=_fake_medallion,
        wave_executor=_fake_wave_executor,
    )
    # Wave 1 (1 failing witness) -> stays Bronze (NOT hydrated into Wave 2)
    assert res.waves[0].promoted_ids == []
    assert "run_adjacent_test_modules" not in hydrated_by_task["f03"]
    # Wave 2 (corroborated on 2nd failing witness) -> promotes to Silver & hydrates into Wave 3!
    assert res.waves[1].promoted_ids == ["run_adjacent_test_modules"]
    assert "run_adjacent_test_modules" in hydrated_by_task["f05"]


def test_diagnostics_recognizes_child_done_as_terminal(tmp_path: Path) -> None:
    from tinderbox.host import FORM, PROTOCOL_FORM, SENT
    from tinderbox.log import SqliteLog
    from kindling.eval.diagnostics import analyze_stores

    log_path = tmp_path / "work.log"
    with SqliteLog.create(log_path) as log:
        log.append({"form": PROTOCOL_FORM, "protocol": "p1", "body": {"name": "Work"}})
        log.append(
            {
                "form": FORM,
                "kind": SENT,
                "role": "Work/workshop",
                "message": {
                    "protocol": "p1",
                    "message": "ChildDone",
                    "keys": {"passId": "task1.r1c1.p1"},
                    "in": {},
                    "out": {"outcome": "done"},
                },
            }
        )
        rep = analyze_stores(log, None)
    assert rep.overall.enactments == 1
    assert rep.overall.done_count == 1
    assert rep.overall.in_progress_count == 0

