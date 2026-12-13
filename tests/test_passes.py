"""Single-pass ``Work`` protocol, configurable ``passes`` budget, crash-safe
pass continuation on restart, and ``ShellMcp`` sharing ``WorkshopInfo``
without environment duplication (iteration 9)."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest
from charter.engine import Engine
from pydantic import ValidationError

from tinderbox.host import Host, SqliteState, SubmitResult
from tinderbox.log import SqliteLog
from tinderbox.runtime import load_protocol

from conftest import APP, DOCKER, IMAGE, PORT, PYTHON, ROOT, Deployment, deployed, port_free, scripted, shell, until
from kindling.sandbox import Containers, deployment_of
from kindling.shell import ShellMcpConfig
from kindling.workshop import Bench, Repository
from kindling.workspace import BadPassId, Directory, Git, parse_pass_id, pass_id
from people import Json, outcome, sent, signed_in
from test_workshop import SMALL, ended, messages, record, sealed, trees, values

PLAN = load_protocol(APP / "protocols" / "plan.protocol.json")
TRIAGE = load_protocol(APP / "protocols" / "triage.protocol.json")
WORK = load_protocol(APP / "protocols" / "work.protocol.json")
INTEGRATE = load_protocol(APP / "protocols" / "integrate.protocol.json")


def test_pass_id_helpers() -> None:
    """``pass_id`` and ``parse_pass_id`` handle dotted task ids and reject
    malformed values."""
    assert pass_id("T-1", 1) == "T-1.p1"
    assert pass_id("P-1.1", 2) == "P-1.1.p2"
    assert parse_pass_id("T-1.p1") == ("T-1", 1)
    assert parse_pass_id("P-1.1.p2") == ("P-1.1", 2)
    assert parse_pass_id("T.p1.p3") == ("T.p1", 3)

    with pytest.raises(BadPassId):
        pass_id("T-1", 0)
    for bad in ("T-1", "T-1.p", "T-1.p0", "T-1.p01", ".p1", "T-1.p-1", "T-1.px", ""):
        with pytest.raises(BadPassId):
            parse_pass_id(bad)


async def test_passes_1_return_ends_immediately(tmp_path: Path) -> None:
    """With ``passes: 1``, a ``Return`` on pass 1 immediately ends the task
    with ``outcome="not_done"``, removes the worktree, and opens no pass 2."""
    async with deployed(tmp_path / "data", settings={"passes": "1"}) as deployment:
        async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
            await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
            await olga.plan("P-1", "T-1", "One shot", "Do it right the first time")
            assert (await olga.assign("T-1")).status_code == 201
            await sealed(rita, "T-1", attempt=1)
            assert (trees(deployment) / "T-1").exists()

            assert (await rita.review("T-1", "Return", {"fix": "Needs rework"}, attempt=1)).status_code == 201
            said = await ended(olga, "T-1", "Returned", attempt=1)
            assert said["outcome"] == "not_done"
            assert await outcome(olga, "T-1") == "not_done"
            assert not (trees(deployment) / "T-1").exists()
            assert (await olga.client.get("/record", params={"keys": json.dumps({"passId": "T-1.p2"})})).status_code == 404
            assert sent(await olga.entries(20, task="T-1")) == ["Assign", "Ready", "Specified", "Mapped", "Critiqued", "Approved", "Patch", "Sealed", "Return", "Returned"]


async def test_passes_2_return_opens_second_pass_and_exhausts(tmp_path: Path) -> None:
    """With ``passes: 2``, ``Return`` on pass 1 keeps the worktree alive and
    opens pass 2 carrying ``priorFix`` on the same branch; ``Return`` on
    pass 2 closes with ``outcome="not_done"`` and removes the worktree."""
    patch = tmp_path / "scripted.yml"
    patch.write_text(scripted("ShellWorker") + shell(), encoding="utf-8")
    async with deployed(tmp_path / "data", APP / "agent.yml", patch, settings={"passes": "2"}) as deployment:
        deployment.makeup(SMALL, "small", "Small")
        git = Git(deployment.repository)
        began = git.head("main")
        async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
            await olga.plan("small", "T-1", "Two tries", "write a.txt: pass one", about="small:board")
            assert (await olga.assign("T-1")).status_code == 201
            take1 = await sealed(rita, "T-1", attempt=1)
            commit1 = take1["in"]["commit"]

            assert (await rita.review("T-1", "Return", {"fix": "write b.txt: pass two"}, attempt=1)).status_code == 201
            said1 = await ended(olga, "T-1", "Returned", attempt=1)
            assert said1["outcome"] == "fixes"

            # Pass 2 is opened automatically with priorCommit and priorFix on the same branch.
            take2 = await sealed(rita, "T-1", attempt=2)
            commit2 = take2["in"]["commit"]
            p2 = values(await record(olga, "T-1", attempt=2))
            assert (p2["attempt"], p2["priorCommit"], p2["priorFix"]) == (2, commit1, "write b.txt: pass two")
            assert (trees(deployment) / "T-1" / "a.txt").read_text(encoding="utf-8") == "pass one"
            assert (trees(deployment) / "T-1" / "b.txt").read_text(encoding="utf-8") == "pass two"
            assert git.out("log", "--format=%H %s", f"{began}..kindling/T-1").splitlines() == [f"{commit2} Patch 2 of T-1", f"{commit1} Patch 1 of T-1"]

            # Return on pass 2 hits the budget: not_done, worktree removed, no pass 3.
            assert (await rita.review("T-1", "Return", {"fix": "still wrong"}, attempt=2)).status_code == 201
            said2 = await ended(olga, "T-1", "Returned", attempt=2)
            assert said2["outcome"] == "not_done"
            assert await outcome(olga, "T-1") == "not_done"
            assert not (trees(deployment) / "T-1").exists()
            assert (await olga.client.get("/record", params={"keys": json.dumps({"passId": "T-1.p3"})})).status_code == 404


async def test_passes_4_three_returns_and_take_on_fourth(tmp_path: Path) -> None:
    """With ``passes: 4``, three returns open passes 2, 3, and 4 on the same
    branch with each ``priorFix`` carried to the worker; ``Take`` on pass 4
    merges all four commits to ``main`` with ``outcome="done"``."""
    patch = tmp_path / "scripted.yml"
    patch.write_text(scripted("ShellWorker") + shell(), encoding="utf-8")
    async with deployed(tmp_path / "data", APP / "agent.yml", patch, settings={"passes": "4"}) as deployment:
        deployment.makeup(SMALL, "small", "Small")
        git = Git(deployment.repository)
        began = git.head("main")
        async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
            await olga.plan("small", "T-1", "Four passes", "write p1.txt: one", about="small:board")
            assert (await olga.assign("T-1")).status_code == 201

            commits: list[str] = []
            for attempt, next_fix in ((1, "write p2.txt: two"), (2, "write p3.txt: three"), (3, "write p4.txt: four")):
                take = await sealed(rita, "T-1", attempt=attempt)
                commits.append(take["in"]["commit"])
                assert (await rita.review("T-1", "Return", {"fix": next_fix}, attempt=attempt)).status_code == 201
                assert (await ended(olga, "T-1", "Returned", attempt=attempt))["outcome"] == "fixes"

            take4 = await sealed(rita, "T-1", attempt=4)
            commits.append(take4["in"]["commit"])
            assert git.out("log", "--format=%s", f"{began}..kindling/T-1").splitlines() == [
                "Patch 4 of T-1",
                "Patch 3 of T-1",
                "Patch 2 of T-1",
                "Patch 1 of T-1",
            ]
            assert (await rita.take("T-1", attempt=4)).status_code == 201
            said = await ended(olga, "T-1", "Merged", attempt=4)
            assert said["outcome"] == "done" and said["merge"] == git.head("main")
            assert await outcome(olga, "T-1") == "done"
            for name, text in (("p1.txt", "one"), ("p2.txt", "two"), ("p3.txt", "three"), ("p4.txt", "four")):
                assert (deployment.repository / name).read_text(encoding="utf-8") == text
            assert not (trees(deployment) / "T-1").exists()


async def test_drop_on_pass_1_ends_immediately_and_removes_worktree(tmp_path: Path) -> None:
    """``Drop`` on pass 1 immediately removes the worktree and closes with
    ``Dropped(outcome="not_done")`` even when ``passes: 3``."""
    async with deployed(tmp_path / "data", settings={"passes": "3"}) as deployment:
        async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
            await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
            await olga.plan("P-1", "T-1", "Drop me", "Obsolete task")
            assert (await olga.assign("T-1")).status_code == 201
            await sealed(rita, "T-1", attempt=1)
            assert (trees(deployment) / "T-1").exists()

            assert (await rita.review("T-1", "Drop", {"dropReason": "No longer needed"}, attempt=1)).status_code == 201
            said = await ended(olga, "T-1", "Dropped", attempt=1)
            assert said["outcome"] == "not_done" and said["dropReason"] == "No longer needed"
            assert await outcome(olga, "T-1") == "not_done"
            facts = await olga.task("T-1")
            assert facts["reason"] == "No longer needed"
            assert not (trees(deployment) / "T-1").exists()
            assert (await olga.client.get("/record", params={"keys": json.dumps({"passId": "T-1.p2"})})).status_code == 404


def _word(submitted: SubmitResult) -> str:
    said: str = submitted["outcome"]["outcome"]
    return said


async def test_crash_safe_pass_continuation_on_restart(tmp_path: Path) -> None:
    """If the process crashes right after ``Returned(outcome="fixes")`` is
    committed to the log (before ``Assign`` for pass 2 is submitted),
    starting the deployment scans open workspaces on ``ctx.ready`` and opens
    pass 2 with ``priorCommit`` and ``priorFix``."""
    data = tmp_path / "data"
    deployment = Deployment(data, port_free(PORT))
    deployment.setup()

    # Plan the project and task cleanly in the knowledge base, then stop so we
    # can drive pass 1 up to Returned(outcome="fixes") and simulate a crash
    # right before Assign for pass 2.
    await deployment.start()
    try:
        async with signed_in(deployment, "olga", "Work/lead") as olga:
            await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
            await olga.plan("P-1", "T-1", "Crash recovery", "First pass")
    finally:
        deployment.stop()

    log_store = SqliteLog.open(data / "work.log")
    state_store = SqliteState.open(data / "work.state")
    try:
        roles = (
            [(PLAN, r) for r in ("lead", "planner")]
            + [(TRIAGE, r) for r in ("lead", "classifier", "policy")]
            + [(WORK, r) for r in ("lead", "workshop", "specifier", "explorer", "challenger", "readiness", "worker", "reviewer")]
            + [(INTEGRATE, r) for r in ("lead", "coordinator", "resolver", "reviewer")]
        )
        host = Host(log_store, roles, state_store)
        bench = Bench(
            Directory(data / "workspaces"),
            {"P-1": Repository(path=str(deployment.repository), branch="main")},
            data,
            Containers(deployment_of(data / "workspaces"), DOCKER),
            10.0,
            IMAGE,
            passes=3,
        )
        work_hash = WORK.content_hash
        keys = {"passId": "T-1.p1"}

        def send(role: str, message: str, out: dict[str, Any]) -> None:
            turn = host.opening(work_hash, role) if message == "Assign" else host.turn(work_hash, role, keys)
            assert turn is not None
            [template] = [t for t in turn["templates"] if t["message"] == message]
            assert _word(host.submit(role, Engine.fill(template, out))) == "accepted"

        send(
            "lead",
            "Assign",
            {"passId": "T-1.p1", "taskId": "T-1", "projectId": "P-1", "title": "Crash recovery", "brief": "First pass", "assignedBy": "olga", "attempt": 1, "priorCommit": "", "priorFix": ""},
        )
        turn = host.turn(work_hash, "workshop", keys)
        assert turn is not None
        assert _word(host.submit("workshop", await bench(turn))) == "accepted"

        send("specifier", "Specified", {"spec": "pass 1 spec"})
        send("explorer", "Mapped", {"dossier": "pass 1 dossier"})
        send("challenger", "Critiqued", {"critique": "ok"})
        send("readiness", "Approved", {"reviewNotes": "ok"})
        (data / "workspaces" / "trees" / "T-1" / "recovered.txt").write_text("from pass 1\n", encoding="utf-8")
        send("worker", "Patch", {"patch": "pass 1 patch"})

        turn = host.turn(work_hash, "workshop", keys)
        assert turn is not None
        sealed_tx = await bench(turn)
        commit1: str = sealed_tx["out"]["commit"]
        assert _word(host.submit("workshop", sealed_tx)) == "accepted"

        send("reviewer", "Return", {"fix": "Apply crash-recovered fix"})

        turn = host.turn(work_hash, "workshop", keys)
        assert turn is not None
        returned_tx = await bench(turn)
        assert returned_tx["out"]["outcome"] == "fixes"
        assert _word(host.submit("workshop", returned_tx)) == "accepted"

        # Simulate crash here: pass 1 Returned(outcome="fixes") is durable, worktree is open, pass 2 is absent.
        assert host.record(work_hash, "lead", {"passId": "T-1.p2"}) is None
        assert (data / "workspaces" / "trees" / "T-1").exists()
    finally:
        state_store.close()
        log_store.close()

    # Now start the real deployment: Workshop.resume_passes should open T-1.p2 on startup.
    await deployment.start()
    try:
        async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
            take2 = await sealed(rita, "T-1", attempt=2)
            assert "Apply crash-recovered fix" in take2["in"]["patch"]
            p2 = values(await record(olga, "T-1", attempt=2))
            assert (p2["attempt"], p2["priorCommit"], p2["priorFix"]) == (2, commit1, "Apply crash-recovered fix")

            assert (await rita.take("T-1", attempt=2)).status_code == 201
            assert (await ended(olga, "T-1", "Merged", attempt=2))["outcome"] == "done"
            assert await outcome(olga, "T-1") == "done"
            assert (deployment.repository / "recovered.txt").read_text(encoding="utf-8") == "from pass 1\n"
            assert not (trees(deployment) / "T-1").exists()
    finally:
        deployment.stop()
        await deployment.containers.remove_left()

    # Starting once more must not open any extra pass.
    await deployment.start()
    try:
        async with signed_in(deployment, "olga", "Work/lead") as olga:
            assert messages(await record(olga, "T-1", attempt=2)) == ["Assign", "Merged"]
            assert (await olga.client.get("/record", params={"keys": json.dumps({"passId": "T-1.p3"})})).status_code == 404
    finally:
        deployment.stop()
        await deployment.containers.remove_left()


def test_shell_mcp_config_validation_and_no_env_duplication(tmp_path: Path) -> None:
    """``ShellMcpConfig`` rejects ``run_limit >= timeout`` (both directly and
    in ``firebox plan``), and neither ``agent.yml`` nor
    ``repositories.example.yml`` duplicates ``KINDLING_WORKSPACES`` or
    ``KINDLING_DOCKER``."""
    valid = ShellMcpConfig(roles=["Work/worker"], module="kindling.shell", timeout=60.0, run_limit=30.0)
    assert valid.run_limit == 30.0

    with pytest.raises(ValidationError, match="run_limit"):
        ShellMcpConfig(roles=["Work/worker"], module="kindling.shell", timeout=60.0, run_limit=60.0)
    with pytest.raises(ValidationError, match="run_limit"):
        ShellMcpConfig(roles=["Work/worker"], module="kindling.shell", timeout=30.0, run_limit=45.0)
    with pytest.raises(ValidationError):
        ShellMcpConfig(roles=["Work/worker"], module="kindling.shell", timeout=60.0, run_limit=0.0)

    bad = tmp_path / "bad-shell.yml"
    bad.write_text("- {id: shell, config: {timeout: 30, run_limit: 30}}\n", encoding="utf-8")
    done = subprocess.run(
        [str(PYTHON), "-m", "firebox", "plan", str(APP / "tinderbox.yml"), "--patch", str(APP / "agent.yml"), "--patch", str(APP / "model.example.yml"), "--patch", str(bad)],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert done.returncode != 0
    assert "run_limit" in (done.stderr + done.stdout)

    for yaml_file in (APP / "agent.yml", APP / "repositories.example.yml"):
        text = yaml_file.read_text(encoding="utf-8")
        assert "KINDLING_WORKSPACES" not in text, yaml_file
        assert "KINDLING_DOCKER" not in text, yaml_file
