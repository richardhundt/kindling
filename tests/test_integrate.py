"""Tests for Iteration 14: Batched merge train & agent conflict resolution
(``Integrate`` protocol, ``kindling.integrate:Integrator``, ``ShellMcp`` /
``ReviewMcp`` integration workspace support, and ``kindling queue`` CLI)."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from firebox import Context
from charter.engine import Engine
from charter.model.protocol import Protocol

from tinderbox.host import Actor, Turn
from tinderbox.runtime import RoleActor, RoleConfig, Runtime

from conftest import APP, ROOT, deployed, until
from kindling.integrate import QueueItem, find_conflict_markers, select_batch
from kindling.workshop import WorkshopInfo
from kindling.workspace import Directory, Git, batch_workspace_id
from people import signed_in


# -- Test helper actor plugins --------------------------------------------------------


class CombineConflictResolver(RoleActor[RoleConfig]):
    """Test resolver that verifies git conflict markers exist in ``shared.txt``
    and combines both sides cleanly, or fixes ``mod_b.py`` for semantic tests."""

    needs = (Runtime, WorkshopInfo)

    def actor(self, ctx: Context, protocol: Protocol, role: str) -> Actor:
        directory = Directory(ctx.get(WorkshopInfo).directory)

        def resolve(turn: Turn) -> Any:
            [template] = [t for t in turn["templates"] if t["message"] == "Resolved"]
            batch_id = str(template["keys"]["batchId"])
            ws = directory.open(batch_workspace_id(batch_id))
            tree = Path(ws.tree)

            shared = tree / "shared.txt"
            if shared.exists():
                raw = shared.read_text(encoding="utf-8")
                assert "<<<<<<<" in raw and ">>>>>>>" in raw, f"expected conflict markers in shared.txt, got:\n{raw}"
                # Combine both sides' lines cleanly with zero conflict markers.
                kept = [
                    line
                    for line in raw.splitlines()
                    if not line.startswith(("<<<<<<<", "=======", ">>>>>>>"))
                ]
                shared.write_text("\n".join(kept) + "\n", encoding="utf-8")
                return Engine.fill(template, {"resolutionSummary": "Merged both sides of shared.txt cleanly."})

            mod_b = tree / "mod_b.py"
            if mod_b.exists():
                mod_b.write_text(
                    "import mod_a\n\ndef verify():\n    assert mod_a.VALUE == 10, f'expected 10, got {mod_a.VALUE}'\n",
                    encoding="utf-8",
                )
                return Engine.fill(template, {"resolutionSummary": "Updated mod_b.py to match mod_a.VALUE == 10."})

            return Engine.fill(template, {"resolutionSummary": "No matching fixture file found."})

        return resolve


class SharedFileWorker(RoleActor[RoleConfig]):
    """Test worker for ``Work/worker`` that writes a task-specific line to ``shared.txt``."""

    needs = (Runtime, WorkshopInfo)

    def actor(self, ctx: Context, protocol: Protocol, role: str) -> Actor:
        directory = Directory(ctx.get(WorkshopInfo).directory)

        def work(turn: Turn) -> Any:
            [template] = [t for t in turn["templates"] if t["message"] == "Patch"]
            task_id = str(template["in"]["taskId"])
            ws = directory.open(task_id)
            (Path(ws.tree) / "shared.txt").write_text(f"value={task_id}\n", encoding="utf-8")
            return Engine.fill(template, {"patch": f"Set shared.txt to value={task_id}"})

        return work


def _make_branch(repo: Path, branch: str, files: dict[str, str], message: str, *, base: str = "main") -> str:
    """Create *branch* from *base* in a temporary detached worktree, write *files*,
    commit, remove the temp worktree, and return the commit SHA."""
    git = Git(repo)
    base_sha = git.head(base)
    tmp_tree = repo.parent / f"tmp-{branch.replace('/', '-')}"
    git.run("worktree", "add", "-q", "-b", branch, str(tmp_tree), base_sha)
    try:
        for rel, content in files.items():
            target = tmp_tree / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(content, encoding="utf-8")
        tree_git = Git(tmp_tree)
        assert tree_git.commit(message)
        sha = tree_git.head()
    finally:
        git.run("worktree", "remove", "--force", str(tmp_tree))
    return sha


async def _wait_batch(client: Any, batch_id: str, statuses: set[str]) -> dict[str, Any]:
    async def look() -> dict[str, Any] | None:
        resp = await client.get("/integrate/queue")
        assert resp.status_code == 200, resp.text
        for batch in resp.json()["batches"]:
            if batch["batch_id"] == batch_id and batch["status"] in statuses:
                return batch
        return None

    return await until(look, f"batch {batch_id} in {sorted(statuses)}")


async def _wait_all_items_done(client: Any, project: str, count: int) -> list[dict[str, Any]]:
    async def look() -> list[dict[str, Any]] | None:
        resp = await client.get("/integrate/queue", params={"project": project})
        assert resp.status_code == 200, resp.text
        items = resp.json()["projects"].get(project, [])
        if len(items) >= count and all(it["status"] in ("landed", "failed") for it in items):
            return items
        return None

    return await until(look, f"{count} queue items settled on {project}")


# -- Pure unit tests ------------------------------------------------------------------


def test_select_batch_packs_disjoint_files_first() -> None:
    """Disjoint-file tasks are packed into one batch while overlapping tasks
    wait for the next batch."""
    items = [
        QueueItem(task_id="T-1", project="p", commit="a" * 40, branch="kindling/T-1", touched_files=["src/a.py"]),
        QueueItem(task_id="T-2", project="p", commit="b" * 40, branch="kindling/T-2", touched_files=["src/a.py"]),
        QueueItem(task_id="T-3", project="p", commit="c" * 40, branch="kindling/T-3", touched_files=["src/b.py"]),
        QueueItem(task_id="T-4", project="p", commit="d" * 40, branch="kindling/T-4", touched_files=["src/c.py"]),
    ]
    batch1 = select_batch(items, batch_size=4)
    assert [it.task_id for it in batch1] == ["T-1", "T-3", "T-4"]

    # After batch 1 lands, T-2 is selected alone.
    for it in batch1:
        it.status = "landed"
    batch2 = select_batch(items, batch_size=4)
    assert [it.task_id for it in batch2] == ["T-2"]


def test_conflict_marker_guard_detects_markers(tmp_path: Path) -> None:
    """``find_conflict_markers`` catches leftover git conflict markers and
    ignores clean files."""
    repo = tmp_path / "repo"
    repo.mkdir()
    git = Git(repo)
    git.run("init", "-q", "-b", "main")
    (repo / "clean.py").write_text("x = 1\n", encoding="utf-8")
    (repo / "dirty.py").write_text("<<<<<<< HEAD\nx = 1\n=======\nx = 2\n>>>>>>> feat\n", encoding="utf-8")
    assert git.commit("seed")
    assert find_conflict_markers(repo) == ["dirty.py"]
    (repo / "dirty.py").write_text("x = 3\n", encoding="utf-8")
    assert find_conflict_markers(repo) == []


# -- End-to-end deployment tests ------------------------------------------------------


async def test_clean_batched_merge_lands_multiple_branches_in_one_check(tmp_path: Path) -> None:
    """Three disjoint concurrent task branches enqueued together land in a
    single deterministic batch with one containerized check and zero LLM turns."""
    check_cmd = "python3 -c 'import pathlib; assert pathlib.Path(\"README.md\").exists()'"
    async with deployed(tmp_path / "data", checks=(("batchproj", check_cmd),)) as dep:
        c1 = _make_branch(dep.repository, "kindling/T-1", {"alpha.py": "A = 1\n"}, "Add alpha")
        c2 = _make_branch(dep.repository, "kindling/T-2", {"beta.py": "B = 2\n"}, "Add beta")
        c3 = _make_branch(dep.repository, "kindling/T-3", {"gamma.py": "C = 3\n"}, "Add gamma")

        async with signed_in(dep, "olga", "Work/lead") as olga:
            for tid, sha in (("T-1", c1), ("T-2", c2), ("T-3", c3)):
                r = await olga.client.post("/integrate/enqueue", json={"project": "batchproj", "task_id": tid, "commit": sha, "flush": False})
                assert r.status_code == 200, r.text

            flushed = await olga.client.post("/integrate/flush", json={"project": "batchproj"})
            assert flushed.status_code == 200, flushed.text
            assert flushed.json()["started"] == ["batchproj-b1"]

            batch = await _wait_batch(olga.client, "batchproj-b1", {"landed"})
            assert batch["task_ids"] == ["T-1", "T-2", "T-3"]
            assert batch["check"] == "passed"
            assert batch["conflict_task"] is None
            assert batch["merge_sha"] == Git(dep.repository).head("main")

        assert (dep.repository / "alpha.py").read_text(encoding="utf-8") == "A = 1\n"
        assert (dep.repository / "beta.py").read_text(encoding="utf-8") == "B = 2\n"
        assert (dep.repository / "gamma.py").read_text(encoding="utf-8") == "C = 3\n"


async def test_semantic_conflict_bisects_batch_and_routes_culprit_to_resolver_and_reviewer(tmp_path: Path) -> None:
    """Two disjoint tasks that each pass check alone yet fail when combined:
    batch 1 binary-splits into .L (lands cleanly) and .R (fails check against
    fresh main -> resolver fixes -> reviewer approves -> lands)."""
    patch = tmp_path / "resolver.yml"
    patch.write_text(
        "- id: resolver\n"
        "  disabled: true\n"
        "- id: test-resolver\n"
        "  name: test_integrate:CombineConflictResolver\n"
        "  config:\n"
        "    role: Integrate/resolver\n",
        encoding="utf-8",
    )
    check_cmd = (
        "python3 -c '"
        "import importlib, glob; "
        "[importlib.import_module(f[:-3]).verify() for f in sorted(glob.glob(\"mod_*.py\"))]"
        "'"
    )
    async with deployed(tmp_path / "data", patch, checks=(("semproj", check_cmd),)) as dep:
        # T-1 adds mod_a.py (passes alone).
        c1 = _make_branch(
            dep.repository,
            "kindling/T-1",
            {"mod_a.py": "VALUE = 10\ndef verify():\n    assert VALUE == 10\n"},
            "Add mod_a",
        )
        # T-2 adds mod_b.py (passes alone because mod_a does not exist yet, fails when combined with T-1).
        c2 = _make_branch(
            dep.repository,
            "kindling/T-2",
            {
                "mod_b.py": (
                    "def verify():\n"
                    "    try:\n"
                    "        import mod_a\n"
                    "    except ImportError:\n"
                    "        return\n"
                    "    assert mod_a.VALUE == 20, f'expected 20, got {mod_a.VALUE}'\n"
                )
            },
            "Add mod_b",
        )

        async with signed_in(dep, "olga", "Work/lead") as olga, signed_in(dep, "rita", "Integrate/reviewer") as rita:
            assert (await olga.client.post("/integrate/enqueue", json={"project": "semproj", "task_id": "T-1", "commit": c1, "flush": False})).status_code == 200
            assert (await olga.client.post("/integrate/enqueue", json={"project": "semproj", "task_id": "T-2", "commit": c2, "flush": False})).status_code == 200
            assert (await olga.client.post("/integrate/flush", json={"project": "semproj"})).status_code == 200

            # Parent batch splits; .L lands T-1; .R fails check and routes T-2 to resolver -> reviewer.
            parent = await _wait_batch(olga.client, "semproj-b1", {"split"})
            assert parent["split_left"] == ["T-1"]
            assert parent["split_right"] == ["T-2"]

            left = await _wait_batch(olga.client, "semproj-b1.L", {"landed"})
            assert left["check"] == "passed"

            right_review = await _wait_batch(olga.client, "semproj-b1.R", {"in_review"})
            assert right_review["conflict_task"] == "T-2"
            assert right_review["resolved_check"] == "passed"
            resolved_commit = right_review["resolved_commit"]
            assert resolved_commit

            # Rita approves the sealed resolution commit.
            async def rita_turn() -> dict[str, Any] | None:
                turns = (await rita.client.get("/turns")).json()
                return next((t for t in turns if t["keys"].get("batchId") == "semproj-b1.R"), None)

            turn = await until(rita_turn, "Integrate/reviewer turn for semproj-b1.R")
            approve = next(t for t in turn["templates"] if t["message"] == "ApproveResolution")
            sent = await rita.client.post("/messages", json={"transaction": Engine.fill(approve, {"takenCommit": resolved_commit})})
            assert sent.status_code == 201, sent.text

            right_landed = await _wait_batch(olga.client, "semproj-b1.R", {"landed"})
            assert right_landed["merge_sha"] == Git(dep.repository).head("main")

            items = await _wait_all_items_done(olga.client, "semproj", 2)
            assert {it["task_id"]: it["status"] for it in items} == {"T-1": "landed", "T-2": "landed"}

        assert (dep.repository / "mod_a.py").exists()
        assert "VALUE == 10" in (dep.repository / "mod_b.py").read_text(encoding="utf-8")


async def test_textual_conflict_marker_guard_reject_and_resolver_approve(tmp_path: Path) -> None:
    """Textual conflict subcase A: offline fallback leaves conflict markers ->
    guard fails check -> reviewer rejects -> main unchanged.
    Subcase B: real resolver combines both sides -> check passes -> reviewer
    approves -> true 2-parent merge commit lands on main."""
    # Subcase A: default offline fallback resolver + conflict-marker guard -> reject
    async with deployed(tmp_path / "case_a" / "data") as dep_a:
        git_a = Git(dep_a.repository)
        (dep_a.repository / "shared.txt").write_text("base\n", encoding="utf-8")
        assert git_a.commit("Add shared.txt")
        base_sha = git_a.head("main")

        # Advance main with T-1 directly
        (dep_a.repository / "shared.txt").write_text("from-main\n", encoding="utf-8")
        assert git_a.commit("Main change")
        main_before = git_a.head("main")

        # T-2 branches off old base_sha and edits the same line
        c2 = _make_branch(dep_a.repository, "kindling/T-2", {"shared.txt": "from-T-2\n"}, "T-2 change", base=base_sha)

        async with signed_in(dep_a, "olga", "Work/lead") as olga, signed_in(dep_a, "rita", "Integrate/reviewer") as rita:
            assert (await olga.client.post("/integrate/enqueue", json={"project": "P-1", "task_id": "T-2", "commit": c2})).status_code == 200
            batch = await _wait_batch(olga.client, "P-1-b1", {"in_review"})
            assert batch["conflict_task"] == "T-2"
            assert batch["conflict_files"] == ["shared.txt"]
            # Conflict-marker guard MUST fail the check even when no project check is configured!
            assert batch["resolved_check"] == "failed"

            async def rita_turn() -> dict[str, Any] | None:
                turns = (await rita.client.get("/turns")).json()
                return next((t for t in turns if t["keys"].get("batchId") == "P-1-b1"), None)

            turn = await until(rita_turn, "Integrate/reviewer turn for P-1-b1")
            reject = next(t for t in turn["templates"] if t["message"] == "RejectResolution")
            sent = await rita.client.post("/messages", json={"transaction": Engine.fill(reject, {"dropReason": "Unresolved conflict markers remain"})})
            assert sent.status_code == 201, sent.text

            done = await _wait_batch(olga.client, "P-1-b1", {"failed"})
            assert done["outcome"] == "failed"
            assert git_a.head("main") == main_before
            assert (dep_a.repository / "shared.txt").read_text(encoding="utf-8") == "from-main\n"

    # Subcase B: real conflict resolver combines both sides -> reviewer approves -> lands
    patch = tmp_path / "resolver_b.yml"
    patch.write_text(
        "- id: resolver\n"
        "  disabled: true\n"
        "- id: test-resolver\n"
        "  name: test_integrate:CombineConflictResolver\n"
        "  config:\n"
        "    role: Integrate/resolver\n",
        encoding="utf-8",
    )
    async with deployed(tmp_path / "case_b" / "data", patch) as dep_b:
        git_b = Git(dep_b.repository)
        (dep_b.repository / "shared.txt").write_text("base\n", encoding="utf-8")
        assert git_b.commit("Add shared.txt")
        base_sha = git_b.head("main")

        (dep_b.repository / "shared.txt").write_text("from-main\n", encoding="utf-8")
        assert git_b.commit("Main change")

        c2 = _make_branch(dep_b.repository, "kindling/T-2", {"shared.txt": "from-T-2\n"}, "T-2 change", base=base_sha)

        async with signed_in(dep_b, "olga", "Work/lead") as olga, signed_in(dep_b, "rita", "Integrate/reviewer") as rita:
            assert (await olga.client.post("/integrate/enqueue", json={"project": "P-1", "task_id": "T-2", "commit": c2})).status_code == 200
            batch = await _wait_batch(olga.client, "P-1-b1", {"in_review"})
            assert batch["conflict_task"] == "T-2"
            assert batch["resolved_check"] == "none"
            resolved_commit = batch["resolved_commit"]
            assert resolved_commit

            async def rita_turn() -> dict[str, Any] | None:
                turns = (await rita.client.get("/turns")).json()
                return next((t for t in turns if t["keys"].get("batchId") == "P-1-b1"), None)

            turn = await until(rita_turn, "Integrate/reviewer turn for P-1-b1")
            approve = next(t for t in turn["templates"] if t["message"] == "ApproveResolution")
            sent = await rita.client.post("/messages", json={"transaction": Engine.fill(approve, {"takenCommit": resolved_commit})})
            assert sent.status_code == 201, sent.text

            landed = await _wait_batch(olga.client, "P-1-b1", {"landed"})
            assert landed["merge_sha"] == git_b.head("main")

        # Verify both sides preserved and true 2-parent merge commit
        content = (dep_b.repository / "shared.txt").read_text(encoding="utf-8")
        assert "from-main" in content and "from-T-2" in content
        assert "<<<<<<<" not in content
        parents = git_b.out("rev-list", "--parents", "-n", "1", "main").split()
        assert len(parents) == 3, f"expected 2-parent merge commit, got {parents}"


async def test_auto_resolve_conflicts_on_work_merge_failed(tmp_path: Path) -> None:
    """When ``auto_resolve_conflicts: true``, a ``Work/MergeFailed`` from two
    concurrent tasks automatically enters the merge train, gets resolved, and
    lands once the integration reviewer approves."""
    patch = tmp_path / "auto_resolve.yml"
    patch.write_text(
        "- id: worker\n"
        "  disabled: true\n"
        "- id: test-worker\n"
        "  name: test_integrate:SharedFileWorker\n"
        "  config:\n"
        "    role: Work/worker\n"
        "- id: resolver\n"
        "  disabled: true\n"
        "- id: test-resolver\n"
        "  name: test_integrate:CombineConflictResolver\n"
        "  config:\n"
        "    role: Integrate/resolver\n"
        "- id: integrator\n"
        "  config:\n"
        "    auto_resolve_conflicts: true\n",
        encoding="utf-8",
    )
    async with deployed(tmp_path / "data", patch) as dep:
        git = Git(dep.repository)
        (dep.repository / "shared.txt").write_text("initial\n", encoding="utf-8")
        assert git.commit("Seed shared.txt")

        async with (
            signed_in(dep, "olga", "Work/lead") as olga,
            signed_in(dep, "rita", "Work/reviewer") as rita,
        ):
            await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Demo"})
            await olga.plan("P-1", "T-1", "First edit", "Edit shared.txt for T-1")
            await olga.plan("P-1", "T-2", "Second edit", "Edit shared.txt for T-2")
            assert (await olga.assign("T-1")).status_code == 201
            assert (await olga.assign("T-2")).status_code == 201

            # Wait for both tasks to reach Work/reviewer
            async def both_ready() -> dict[str, dict[str, Any]] | None:
                turns = (await rita.client.get("/turns")).json()
                by_pass = {t["keys"].get("passId"): t for t in turns}
                if "T-1.p1" in by_pass and "T-2.p1" in by_pass:
                    return {"T-1": by_pass["T-1.p1"], "T-2": by_pass["T-2.p1"]}
                return None

            turns = await until(both_ready, "Work/reviewer turns for T-1 and T-2")
            # Take T-1 first -> merges cleanly
            take1 = next(t for t in turns["T-1"]["templates"] if t["message"] == "Take")
            assert (await rita.client.post("/messages", json={"transaction": Engine.fill(take1, {"taken": take1["in"]["commit"]})})).status_code == 201

            async def t1_merged() -> bool | None:
                ent = (await olga.client.get("/entities/Task/T-1")).json()
                return True if ent["properties"].get("outcome") == "done" else None

            await until(t1_merged, "T-1 merged on main")

            # Take T-2 -> hits Work/MergeFailed -> Integrator auto-enqueues T-2!
            take2 = next(t for t in turns["T-2"]["templates"] if t["message"] == "Take")
            assert (await rita.client.post("/messages", json={"transaction": Engine.fill(take2, {"taken": take2["in"]["commit"]})})).status_code == 201

            batch = await _wait_batch(olga.client, "P-1-b1", {"in_review"})
            assert batch["conflict_task"] == "T-2"
            resolved_commit = batch["resolved_commit"]
            assert resolved_commit

            # Rita switches to Integrate/reviewer (016!) and approves!
            assert (await rita.client.patch("/session", json={"role": "Integrate/reviewer"})).status_code == 200

            async def rita_int_turn() -> dict[str, Any] | None:
                res = (await rita.client.get("/turns")).json()
                return next((t for t in res if t["keys"].get("batchId") == "P-1-b1"), None)

            iturn = await until(rita_int_turn, "Integrate/reviewer turn for P-1-b1")
            approve = next(t for t in iturn["templates"] if t["message"] == "ApproveResolution")
            assert (await rita.client.post("/messages", json={"transaction": Engine.fill(approve, {"takenCommit": resolved_commit})})).status_code == 201

            landed = await _wait_batch(olga.client, "P-1-b1", {"landed"})
            assert landed["merge_sha"] == git.head("main")

            # Integrator updates the KB Task entity from MergeFailed ("not_done") -> "done" with merge SHA.
            async def t2_done_in_kb() -> dict[str, Any] | None:
                ent = (await olga.client.get("/entities/Task/T-2")).json()["properties"]
                return ent if ent.get("outcome") == "done" else None

            t2_props = await until(t2_done_in_kb, "T-2 KB outcome updated to done after Integrate landing")
            assert t2_props["merge"] == landed["merge_sha"]
            assert not t2_props.get("reason")

        final = (dep.repository / "shared.txt").read_text(encoding="utf-8")
        assert "value=T-1" in final and "value=T-2" in final


async def test_cli_queue_enqueue_and_flush(tmp_path: Path) -> None:
    """``kindling enqueue``, ``kindling flush``, and ``kindling queue --json``
    drive the merge train cleanly from the CLI."""
    async with deployed(tmp_path / "data") as dep:
        c1 = _make_branch(dep.repository, "kindling/T-cli", {"cli_out.txt": "ok\n"}, "CLI branch")
        key_file = dep.data / "keys" / "olga"
        base_args = [sys.executable, "-m", "kindling", "enqueue", "P-1", "T-cli", "--commit", c1, "--no-flush", "--json", "--api", dep.url, "--as", "olga", "--role", "Work/lead", "--key", str(key_file)]

        enq = subprocess.run(base_args, cwd=ROOT, capture_output=True, text=True, timeout=15)
        assert enq.returncode == 0, enq.stderr
        assert json.loads(enq.stdout)["item"]["status"] == "queued"

        common = ["--api", dep.url, "--as", "olga", "--role", "Work/lead", "--key", str(key_file)]
        flushed = subprocess.run([sys.executable, "-m", "kindling", "flush", "--project", "P-1", "--json", *common], cwd=ROOT, capture_output=True, text=True, timeout=15)
        assert flushed.returncode == 0, flushed.stderr
        assert json.loads(flushed.stdout)["started"] == ["P-1-b1"]

        async with signed_in(dep, "olga", "Work/lead") as olga:
            await _wait_batch(olga.client, "P-1-b1", {"landed"})

        shown = subprocess.run([sys.executable, "-m", "kindling", "queue", "--project", "P-1", "--json", *common], cwd=ROOT, capture_output=True, text=True, timeout=15)
        assert shown.returncode == 0, shown.stderr
        snap = json.loads(shown.stdout)
        assert snap["projects"]["P-1"][0]["status"] == "landed"
        assert snap["batches"][0]["status"] == "landed"
