"""Tests for Tier 0 trace diagnostics, Meta-Harness archive export, and Tier 1 offline eval runner."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

from charter.engine import Engine
from firebox import Context, Entry

from tinderbox.actors import HARNESS, REFUSED, USAGE
from tinderbox.host import Actor, Host
from tinderbox.log import SqliteLog
from tinderbox.runtime import RoleActor, RoleConfig, load_protocol
from tinderbox.trajectory import SqliteTrajectories, TurnName

from kindling.workshop import WorkshopInfo
from kindling.workspace import Directory

from kindling.eval import (
    BenchmarkTask,
    analyze_stores,
    export_archive,
    format_report,
    load_corpus,
    run_eval_with_actor,
    verify_task,
)

ROOT = Path(__file__).resolve().parents[1]
WORK_PROTOCOL = ROOT / "protocols" / "work.protocol.json"


def _fill_and_send(host: Host, protocol_hash: str, role: str, msg_name: str, values: dict[str, Any], *, keys: dict[str, Any] | None = None) -> None:
    if keys is None:
        opening = host.opening(protocol_hash, role)
        assert opening is not None
        template = next(t for t in opening["templates"] if t["message"] == msg_name)
    else:
        turn = host.turn(protocol_hash, role, keys)
        assert turn is not None, f"no turn for {role} on {keys}"
        template = next(t for t in turn["templates"] if t["message"] == msg_name)
    res = host.submit(role, Engine.fill(template, values))
    assert res["outcome"]["outcome"] == "accepted", res


def test_diagnostics_tracks_rejected_reviews_convergence_friction_and_archive(tmp_path: Path) -> None:
    """Tier 0 diagnostics captures rejected reviews, pass-1 take rate, convergence, friction, usage, and archive export."""
    proto = load_protocol(WORK_PROTOCOL)
    ph = proto.content_hash
    roles = [(proto, r.name) for r in proto.roles]

    with SqliteLog.create(tmp_path / "work.log") as log, SqliteTrajectories.create(tmp_path / "work.trajectories") as traj:
        host = Host(log, roles)

        # -- Task T-1: pass 1 check passes, reviewer Returns with fix; pass 2 converges to Take + Merged.
        p1 = {"passId": "T-1.p1"}
        _fill_and_send(
            host, ph, "lead", "Assign",
            {"passId": "T-1.p1", "taskId": "T-1", "projectId": "p", "title": "Fix parse", "brief": "Handle empty input", "assignedBy": "olga", "attempt": 1, "priorCommit": "", "priorFix": ""},
        )
        _fill_and_send(host, ph, "workshop", "Ready", {"workspace": "ws/T-1"}, keys=p1)
        _fill_and_send(host, ph, "specifier", "Specified", {"spec": "Fix parse()"}, keys=p1)
        _fill_and_send(host, ph, "explorer", "Mapped", {"dossier": "parse() dossier"}, keys=p1)
        _fill_and_send(host, ph, "challenger", "Critiqued", {"critique": "ok"}, keys=p1)
        _fill_and_send(host, ph, "readiness", "Approved", {"reviewNotes": "ok"}, keys=p1)
        _fill_and_send(host, ph, "worker", "Patch", {"patch": "Added parser fix"}, keys=p1)
        _fill_and_send(host, ph, "workshop", "Sealed", {"commit": "abc111", "check": "passed"}, keys=p1)
        _fill_and_send(host, ph, "reviewer", "Return", {"fix": "Missing empty-string guard in parse()"}, keys=p1)
        _fill_and_send(host, ph, "workshop", "Returned", {"outcome": "fixes"}, keys=p1)

        p2 = {"passId": "T-1.p2"}
        _fill_and_send(
            host, ph, "lead", "Assign",
            {"passId": "T-1.p2", "taskId": "T-1", "projectId": "p", "title": "Fix parse", "brief": "Handle empty input", "assignedBy": "olga", "attempt": 2, "priorCommit": "abc111", "priorFix": "Missing empty-string guard in parse()"},
        )
        _fill_and_send(host, ph, "workshop", "Ready", {"workspace": "ws/T-1"}, keys=p2)
        _fill_and_send(host, ph, "specifier", "Specified", {"spec": "Add empty-string guard"}, keys=p2)
        _fill_and_send(host, ph, "explorer", "Mapped", {"dossier": "guard dossier"}, keys=p2)
        _fill_and_send(host, ph, "challenger", "Critiqued", {"critique": "ok"}, keys=p2)
        _fill_and_send(host, ph, "readiness", "Approved", {"reviewNotes": "ok"}, keys=p2)
        _fill_and_send(host, ph, "worker", "Patch", {"patch": "Added empty-string guard"}, keys=p2)
        _fill_and_send(host, ph, "workshop", "Sealed", {"commit": "abc222", "check": "passed"}, keys=p2)
        _fill_and_send(host, ph, "reviewer", "Take", {"taken": "abc222"}, keys=p2)
        _fill_and_send(host, ph, "workshop", "Merged", {"merge": "def222", "outcome": "done"}, keys=p2)

        # -- Task T-2: pass 1 Take + Merged immediately under harness B.
        t2 = {"passId": "T-2.p1"}
        _fill_and_send(
            host, ph, "lead", "Assign",
            {"passId": "T-2.p1", "taskId": "T-2", "projectId": "p", "title": "Add flag", "brief": "Add --quiet", "assignedBy": "olga", "attempt": 1, "priorCommit": "", "priorFix": ""},
        )
        _fill_and_send(host, ph, "workshop", "Ready", {"workspace": "ws/T-2"}, keys=t2)
        _fill_and_send(host, ph, "specifier", "Specified", {"spec": "Add --quiet flag"}, keys=t2)
        _fill_and_send(host, ph, "explorer", "Mapped", {"dossier": "flag dossier"}, keys=t2)
        _fill_and_send(host, ph, "challenger", "Critiqued", {"critique": "ok"}, keys=t2)
        _fill_and_send(host, ph, "readiness", "Approved", {"reviewNotes": "ok"}, keys=t2)
        _fill_and_send(host, ph, "worker", "Patch", {"patch": "Added --quiet"}, keys=t2)
        _fill_and_send(host, ph, "workshop", "Sealed", {"commit": "bbb111", "check": "passed"}, keys=t2)
        _fill_and_send(host, ph, "reviewer", "Take", {"taken": "bbb111"}, keys=t2)
        _fill_and_send(host, ph, "workshop", "Merged", {"merge": "bbb222", "outcome": "done"}, keys=t2)

        # Record realistic trajectory events for T-1#1 (sandbox denial, edit error, command loop, decide retry).
        tn1 = TurnName(ph, "worker", p1)
        traj.add(tn1, {"type": "CUSTOM", "name": HARNESS, "value": {"harness_hash": "sha256:harnessA"}}, at=10.0)
        traj.add(tn1, {"type": "TOOL_CALL_START", "toolCallId": "c1", "toolCallName": "shell_read_file"}, at=10.1)
        traj.add(tn1, {"type": "TOOL_CALL_ARGS", "toolCallId": "c1", "delta": '{"path": "../tinderbox/foo.py"}'}, at=10.1)
        traj.add(tn1, {"type": "TOOL_CALL_RESULT", "toolCallId": "c1", "content": "'../tinderbox/foo.py' is outside the workspace: give a path inside it"}, at=10.2)
        traj.add(tn1, {"type": "TOOL_CALL_START", "toolCallId": "c2", "toolCallName": "shell_write_file"}, at=10.3)
        traj.add(tn1, {"type": "TOOL_CALL_ARGS", "toolCallId": "c2", "delta": '{"path": "src/"}'}, at=10.3)
        traj.add(tn1, {"type": "TOOL_CALL_RESULT", "toolCallId": "c2", "content": "'src/' is a directory of the workspace"}, at=10.4)
        for cid in ("c3", "c4"):
            traj.add(tn1, {"type": "TOOL_CALL_START", "toolCallId": cid, "toolCallName": "shell_run"}, at=10.5)
            traj.add(tn1, {"type": "TOOL_CALL_ARGS", "toolCallId": cid, "delta": '{"command": "pytest -q"}'}, at=10.5)
            traj.add(tn1, {"type": "TOOL_CALL_RESULT", "toolCallId": cid, "content": "exited with code 1: AssertionError"}, at=10.6)
        traj.add(tn1, {"type": "CUSTOM", "name": REFUSED, "value": {"why": "missing field"}}, at=10.7)
        traj.add(tn1, {"type": "CUSTOM", "name": USAGE, "value": {"step": "work", "input_tokens": 5000, "output_tokens": 400, "requests": 4, "tool_calls": 4}}, at=10.8)
        traj.finish(
            tn1,
            {
                "cause": 2,
                "attempt": 1,
                "message": "Patch",
                "harness_hash": "sha256:harnessA",
                "usage": {"input_tokens": 6000, "output_tokens": 500, "cache_read_tokens": 0, "cache_write_tokens": 0, "requests": 5, "tool_calls": 4},
            },
            at=15.0,
        )

        # Record clean trajectory run for T-2#1 under harness B.
        tn2 = TurnName(ph, "worker", t2)
        traj.add(tn2, {"type": "CUSTOM", "name": HARNESS, "value": {"harness_hash": "sha256:harnessB"}}, at=20.0)
        traj.finish(
            tn2,
            {
                "cause": 14,
                "attempt": 1,
                "message": "Patch",
                "harness_hash": "sha256:harnessB",
                "usage": {"input_tokens": 2000, "output_tokens": 200, "cache_read_tokens": 0, "cache_write_tokens": 0, "requests": 2, "tool_calls": 1},
            },
            at=22.0,
        )

        report = analyze_stores(log, traj)
        assert report.overall.enactments == 2
        assert report.overall.done_count == 2
        assert report.overall.pass1_take_rate == 0.5
        assert report.overall.convergence_rate == 1.0
        assert report.overall.rejected_review_count == 1
        assert report.overall.check_passed_but_returned == 1

        t1_rep, t2_rep = report.enactments
        assert t1_rep.task_id == "T-1" and t1_rep.passes == 2 and not t1_rep.pass1_taken
        assert len(t1_rep.rejected_reviews) == 1
        assert t1_rep.rejected_reviews[0].fix_or_reason == "Missing empty-string guard in parse()"
        assert t1_rep.rejected_reviews[0].check_passed is True
        assert t1_rep.friction.sandbox_denials == 1
        assert t1_rep.friction.sandbox_paths == ["shell_read_file:../tinderbox/foo.py"]
        assert t1_rep.friction.edit_errors == 1
        assert t1_rep.friction.command_loops == 1
        assert t1_rep.friction.decide_retries == 1
        assert t1_rep.friction.tool_errors == 4
        assert t1_rep.usage["input_tokens"] == 6000 and t1_rep.duration_s == 5.0

        assert t2_rep.task_id == "T-2" and t2_rep.passes == 1 and t2_rep.pass1_taken
        assert set(report.by_harness) == {"sha256:harnessA", "sha256:harnessB"}
        assert "pass1_take=50%" in format_report(report)
        assert "shell_read_file:../tinderbox/foo.py" in format_report(report)

        # Export Meta-Harness archive and verify every file exists and parses cleanly.
        archive = export_archive(
            tmp_path / "iter-000",
            log=log,
            trajectories=traj,
            report=report,
            scores={"pass_rate": 1.0},
            manifest={"split": "train"},
            harness_patch="diff --git a/harness/x b/harness/x\n",
        )
        assert (archive / "manifest.json").is_file()
        assert (archive / "scores.json").is_file()
        assert (archive / "diagnostics.json").is_file()
        assert (archive / "harness.patch").is_file()
        reviews = json.loads((archive / "reviews.json").read_text(encoding="utf-8"))
        assert len(reviews) == 1 and reviews[0]["task_id"] == "T-1"
        t1_trace = [json.loads(line) for line in (archive / "traces" / "T-1.jsonl").read_text(encoding="utf-8").splitlines()]
        assert any(row["source"] == "log" for row in t1_trace)
        assert any(row["source"] == "trajectory" and row["event"]["type"] == "TOOL_CALL_RESULT" for row in t1_trace)


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True).stdout.strip()


class FixingWorker(RoleActor[RoleConfig]):
    """Deterministic worker used in the runner end-to-end test: fixes src/calc.py in WorkshopInfo's workspace."""

    needs = (WorkshopInfo,)

    def actor(self, ctx: Context, protocol: Any, role: str) -> Actor:
        directory = ctx.get(WorkshopInfo).directory

        def work(turn: Any) -> Any:
            template = next(t for t in turn["templates"] if t["message"] == "Patch")
            task_id = template["in"]["taskId"]
            tree = Path(Directory(directory).open(task_id).tree)
            (tree / "src" / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
            return Engine.fill(template, {"patch": "Fixed add() to return a + b."})

        return work


async def test_eval_runner_end_to_end_grades_real_git_repo_and_writes_archive(tmp_path: Path) -> None:
    """verify_task and run_eval_with_actor run against a real git repo and write a valid Meta-Harness archive."""
    repo = tmp_path / "sample-repo"
    (repo / "src").mkdir(parents=True)
    (repo / "tests").mkdir(parents=True)
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.name", "test")
    _git(repo, "config", "user.email", "test@example.invalid")

    # Base commit: buggy add()
    (repo / "src" / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a - b\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    base_sha = _git(repo, "rev-parse", "HEAD")

    # Fix commit: fixed add() + hidden grading test
    (repo / "src" / "calc.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (repo / "tests" / "test_calc.py").write_text("from calc import add\n\ndef test_add() -> None:\n    assert add(2, 3) == 5\n", encoding="utf-8")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "fix")
    fix_sha = _git(repo, "rev-parse", "HEAD")

    task = BenchmarkTask(
        id="sample-add",
        split="train",
        difficulty="easy",
        repo=str(repo),
        base_commit=base_sha,
        fix_commit=fix_sha,
        title="Fix add()",
        brief="Fix add(a, b) in src/calc.py so it returns a + b.",
        test_files=["tests/test_calc.py"],
        test_cmd="pytest -q tests/test_calc.py",
    )

    verified = verify_task(task, tmp_path)
    assert verified.valid and verified.base_failed and verified.fix_passed

    out_dir = tmp_path / "evals" / "iter-000"
    result = await run_eval_with_actor(
        [task],
        root=ROOT,
        out_dir=out_dir,
        split="train",
        worker_entry=Entry(id="worker", name=f"{__name__}:FixingWorker", config={"role": "Work/worker"}),
        timeout_per_task=15.0,
    )
    assert result.total == 1 and result.passed == 1 and result.pass_rate == 1.0
    assert result.tasks[0].enactment_outcome == "done" and result.tasks[0].passes == 1
    assert json.loads((out_dir / "scores.json").read_text(encoding="utf-8"))["pass_rate"] == 1.0
    manifest = json.loads((out_dir / "manifest.json").read_text(encoding="utf-8"))
    assert manifest.get("git_commit") and isinstance(manifest.get("git_dirty"), bool)
    assert (out_dir / "traces" / "sample-add.jsonl").is_file()

    # Reconstruct experiment ledger from the exported archive.
    from kindling.eval import build_experiment_ledger, format_ledger_csv, format_ledger_markdown

    rows = build_experiment_ledger(tmp_path / "evals", repo_root=ROOT)
    assert len(rows) == 1
    assert rows[0].iteration == "iter-000"
    assert rows[0].passed == 1 and rows[0].total == 1
    assert rows[0].git_commit == manifest["git_commit"][:7]
    md = format_ledger_markdown(rows)
    assert "| `iter-000` |" in md and "sample-add" in md
    csv_text = format_ledger_csv(rows)
    assert "sample-add,True,done" in csv_text


def test_corpus_yaml_loads_and_all_commits_exist() -> None:
    """evals/corpus.yml defines 8 train + 4 held-out tasks whose base/fix commits all resolve locally."""
    all_tasks = load_corpus(ROOT / "evals" / "corpus.yml")
    train = load_corpus(ROOT / "evals" / "corpus.yml", split="train")
    held_out = load_corpus(ROOT / "evals" / "corpus.yml", split="held_out")
    assert len(all_tasks) == 12 and len(train) == 8 and len(held_out) == 4
    assert len({t.id for t in all_tasks}) == 12
    for task in all_tasks:
        repo = (ROOT / task.repo).resolve()
        assert repo.is_dir(), f"missing repo for {task.id}: {repo}"
        assert _git(repo, "cat-file", "-t", task.base_commit) == "commit"
        assert _git(repo, "cat-file", "-t", task.fix_commit) == "commit"
