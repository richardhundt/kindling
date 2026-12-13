"""End-to-end tests for in-band ``Checkpoint`` -> ``Checkpointed`` fresh-context continuation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import yaml
from charter.engine import Engine
from firebox import Entry, Kernel, plugins
from tinderbox.knowledge import Ontology, Ref
from tinderbox.log import SqliteLog
from tinderbox.runtime import Runtime
from tinderbox.service import KnowledgeService

from kindling.eval.diagnostics import analyze_stores
from kindling.hydration import hydrate_task_context
from kindling.workspace import Directory, Git, pass_id

APP = Path(__file__).resolve().parent.parent


def _init_repo(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    git = Git(path)
    git.run("init", "-b", "main")
    git.run("config", "user.email", "test@kindling.local")
    git.run("config", "user.name", "Kindling Test")
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    git.run("add", "README.md")
    git.run("commit", "-m", "initial")


def _worker_factory(workspaces_dir: Path, *, checkpoint_on_attempts: set[int]):
    """Return a deterministic Work/worker function that writes a file and either
    checkpoints (for attempts in ``checkpoint_on_attempts``) or sends ``Patch``."""

    def actor(turn: Any) -> Any:
        by = {t["message"]: t for t in turn["templates"]}
        tpl_any = next(iter(by.values()))
        given = tpl_any["in"]
        task_id: str = given["taskId"]
        attempt: int = given["attempt"]
        tree = Path(Directory(workspaces_dir).open(task_id).tree)
        (tree / f"part{attempt}.txt").write_text(f"written in pass {attempt}\n", encoding="utf-8")
        if attempt in checkpoint_on_attempts:
            return Engine.fill(
                by["Checkpoint"],
                {
                    "checkpoint": f"Completed part{attempt}.txt; remaining: write part{attempt + 1}.txt; dead_ends: avoided rework",
                },
            )
        return Engine.fill(
            by["Patch"],
            {
                "patch": f"Finished pass {attempt} after priorFix={given.get('priorFix', '')!r}",
            },
        )

    return actor


def _auto_take(turn: Any) -> Any:
    by = {t["message"]: t for t in turn["templates"]}
    if "Take" not in by:
        return None
    return Engine.fill(by["Take"], {"taken": by["Take"]["in"]["commit"]})


async def _wait_for_messages(log_path: Path, predicate, *, timeout: float = 10.0) -> None:
    async with asyncio.timeout(timeout):
        while True:
            with SqliteLog.open(log_path) as store:
                entries = [kept.value for kept in store.read(0, 5000)]
            if predicate(entries):
                return
            await asyncio.sleep(0.05)


async def _setup_kb(kb_dir: Path, task_id: str, project_id: str) -> None:
    ontology = Ontology.model_validate(yaml.safe_load((APP / "ontology.yml").read_text(encoding="utf-8")))
    work_proto_json = json.loads((APP / "protocols" / "work.protocol.json").read_text(encoding="utf-8"))
    with KnowledgeService.create(kb_dir, ontology) as service:
        await service.administration.load(work_proto_json)
        for scope in (
            "Project:read",
            "Project:write",
            "Component:read",
            "Task:read",
            "Task:write",
            "AcceptanceCriterion:read",
            "AcceptanceCriterion:write",
            "PassNote:read",
            "PassNote:write",
            "Convention:read",
            "Convention:write",
            "knowledge.marks:read",
            "knowledge.marks:write",
        ):
            await service.administration.grant("bridge", scope)
        await service.knowledge.put("Project", {"project_id": project_id, "name": project_id, "branch": "main"})
        await service.knowledge.put("Task", {"task_id": task_id, "title": "Multi-pass task", "brief": "Do two vertical slices"})
        await service.knowledge.link(Ref(type="Task", id=task_id), "of_project", Ref(type="Project", id=project_id))


async def test_checkpoint_opens_fresh_pass_persists_pass_note_and_merges(tmp_path: Path) -> None:
    """Pass 1 Checkpoint commits partial progress, records a bridged PassNote,
    and automatically opens Pass 2 with priorCommit + priorFix; Pass 2 finishes
    with Patch -> Sealed -> Take -> Merged carrying both commits to main."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    data = tmp_path / "data"
    data.mkdir()
    kb_dir = data / "kb"
    await _setup_kb(kb_dir, "T-CP1", "demo")

    workspaces_dir = data / "workspaces"
    worker_fn = _worker_factory(workspaces_dir, checkpoint_on_attempts={1})

    # Register worker_fn via a small runtime mount: use Entry for everything except worker & reviewer,
    # which we bind directly on the Runtime after start (or via module helper).
    work_proto = str((APP / "protocols" / "work.protocol.json").resolve())
    entries = [
        Entry(id="log", name="sqlite-log", config={"file": "data/work.log"}),
        Entry(id="state", name="sqlite-state", config={"file": "data/work.state"}),
        Entry(id="knowledge", name="knowledge-server", config={"directory": "data/kb"}),
        Entry(id="runtime", name="runtime", config={"protocols": [work_proto]}),
        Entry(id="rest", name="rest", config={"title": "Checkpoint Test"}),
        Entry(
            id="workshop",
            name="kindling.workshop:Workshop",
            config={
                "role": "Work/workshop",
                "directory": "data/workspaces",
                "repositories": {"demo": {"path": str(repo), "branch": "main"}},
                "passes": 3,
                "containers": 1,
            },
        ),
        Entry(id="specifier", name="function", config={"role": "Work/specifier", "function": "kindling.worker:specifier"}),
        Entry(id="explorer", name="function", config={"role": "Work/explorer", "function": "kindling.worker:explorer"}),
        Entry(id="challenger", name="function", config={"role": "Work/challenger", "function": "kindling.worker:challenger"}),
        Entry(id="readiness", name="function", config={"role": "Work/readiness", "function": "kindling.worker:readiness"}),
        Entry(
            id="bridge",
            name="bridge",
            config={
                "as": "bridge",
                "facts": {
                    "Work": {
                        "Assign": [{"entity": "Task", "id": "taskId", "set": {"pass_id": "passId", "attempt": "attempt"}}],
                        "Checkpointed": [
                            {"entity": "Task", "id": "taskId", "set": {"commit": "commit", "fix": "checkpoint", "outcome": "outcome"}},
                            {"entity": "PassNote", "id": "passId", "set": {"attempt": "attempt", "commit": "commit", "remaining": "checkpoint"}},
                            {"link": "note_of", "from": {"PassNote": "passId"}, "to": {"Task": "taskId"}},
                        ],
                        "Merged": [{"entity": "Task", "id": "taskId", "set": {"merge": "merge", "outcome": "outcome"}}],
                    }
                },
            },
        ),
    ]

    kernel = Kernel(plugins(entries), root=tmp_path)
    await kernel.start(strict=True)
    try:
        runtime = kernel.get(Runtime)
        with runtime.assign("Work/worker", worker_fn), runtime.assign("Work/reviewer", _auto_take):
            lead = runtime.acting("Work/lead")
            opening = lead.opening()
            assert opening is not None
            tx = Engine.fill(
                opening["templates"][0],
                {
                    "passId": pass_id("T-CP1", 1),
                    "taskId": "T-CP1",
                    "projectId": "demo",
                    "title": "Multi-pass task",
                    "brief": "Do two vertical slices",
                    "assignedBy": "tester",
                    "attempt": 1,
                    "priorCommit": "",
                    "priorFix": "",
                },
            )
            assert lead.submit(tx, by="tester")["outcome"]["outcome"] == "accepted"

            await _wait_for_messages(
                data / "work.log",
                lambda rows: any(
                    r.get("form") == "host.entry/1"
                    and r.get("kind") == "sent"
                    and r["message"].get("message") == "Merged"
                    and (r["message"].get("keys") or {}).get("passId") == "T-CP1.p2"
                    for r in rows
                ),
            )

            # Verify pass 2 received priorCommit and priorFix from pass 1's Checkpointed.
            p1_rec = runtime.acting("Work/workshop").record({"passId": "T-CP1.p1"})
            p2_rec = runtime.acting("Work/workshop").record({"passId": "T-CP1.p2"})
            assert p1_rec is not None and p2_rec is not None
            p1_vals = {k: v for c in p1_rec["cells"] for k, v in c["values"].items()}
            p2_vals = {k: v for c in p2_rec["cells"] for k, v in c["values"].items()}
            assert p1_vals["outcome"] == "fixes"
            assert p2_vals["attempt"] == 2
            assert p2_vals["priorCommit"] == p1_vals["commit"]
            assert "Completed part1.txt" in p2_vals["priorFix"]

            # Verify both pass 1 and pass 2 commits landed on main and worktree is removed.
            assert (repo / "part1.txt").read_text(encoding="utf-8") == "written in pass 1\n"
            assert (repo / "part2.txt").read_text(encoding="utf-8") == "written in pass 2\n"
            assert not (workspaces_dir / "trees" / "T-CP1").exists()

            # Wait briefly for bridge to ingest Checkpointed -> PassNote, then verify KB pre-hydration sees it.
            kb = kernel.get(KnowledgeService)
            async with asyncio.timeout(5.0):
                while True:
                    hydrated = await hydrate_task_context(kb, "T-CP1")
                    if "Completed part1.txt" in hydrated:
                        break
                    await asyncio.sleep(0.05)
            assert "### Prior Pass Notes" in hydrated
            assert "Completed part1.txt" in hydrated
    finally:
        await kernel.stop()

    with SqliteLog.open(data / "work.log") as store:
        report = analyze_stores(store, None)
    assert len(report.enactments) == 1
    assert report.enactments[0].outcome == "done"
    assert report.enactments[0].passes == 2


async def test_checkpoint_at_pass_limit_ends_not_done(tmp_path: Path) -> None:
    """With ``passes=1``, ``Checkpoint`` on pass 1 commits partial work, removes
    the worktree, emits ``Checkpointed(outcome="not_done")``, opens no pass 2,
    and diagnostics classify the task as ``exhausted``."""
    repo = tmp_path / "repo"
    _init_repo(repo)
    data = tmp_path / "data"
    data.mkdir()
    await _setup_kb(data / "kb", "T-CP2", "demo")

    workspaces_dir = data / "workspaces"
    worker_fn = _worker_factory(workspaces_dir, checkpoint_on_attempts={1})
    work_proto = str((APP / "protocols" / "work.protocol.json").resolve())

    entries = [
        Entry(id="log", name="sqlite-log", config={"file": "data/work.log"}),
        Entry(id="state", name="sqlite-state", config={"file": "data/work.state"}),
        Entry(id="knowledge", name="knowledge-server", config={"directory": "data/kb"}),
        Entry(id="runtime", name="runtime", config={"protocols": [work_proto]}),
        Entry(id="rest", name="rest", config={"title": "Checkpoint Exhaust Test"}),
        Entry(
            id="workshop",
            name="kindling.workshop:Workshop",
            config={
                "role": "Work/workshop",
                "directory": "data/workspaces",
                "repositories": {"demo": {"path": str(repo), "branch": "main"}},
                "passes": 1,
                "containers": 1,
            },
        ),
        Entry(id="specifier", name="function", config={"role": "Work/specifier", "function": "kindling.worker:specifier"}),
        Entry(id="explorer", name="function", config={"role": "Work/explorer", "function": "kindling.worker:explorer"}),
        Entry(id="challenger", name="function", config={"role": "Work/challenger", "function": "kindling.worker:challenger"}),
        Entry(id="readiness", name="function", config={"role": "Work/readiness", "function": "kindling.worker:readiness"}),
    ]

    kernel = Kernel(plugins(entries), root=tmp_path)
    await kernel.start(strict=True)
    try:
        runtime = kernel.get(Runtime)
        with runtime.assign("Work/worker", worker_fn), runtime.assign("Work/reviewer", _auto_take):
            lead = runtime.acting("Work/lead")
            opening = lead.opening()
            assert opening is not None
            tx = Engine.fill(
                opening["templates"][0],
                {
                    "passId": pass_id("T-CP2", 1),
                    "taskId": "T-CP2",
                    "projectId": "demo",
                    "title": "Single pass budget",
                    "brief": "Exhaust on checkpoint",
                    "assignedBy": "tester",
                    "attempt": 1,
                    "priorCommit": "",
                    "priorFix": "",
                },
            )
            assert lead.submit(tx, by="tester")["outcome"]["outcome"] == "accepted"

            await _wait_for_messages(
                data / "work.log",
                lambda rows: any(
                    r.get("form") == "host.entry/1"
                    and r.get("kind") == "sent"
                    and r["message"].get("message") == "Checkpointed"
                    and (r["message"].get("out") or {}).get("outcome") == "not_done"
                    for r in rows
                ),
            )
            assert runtime.acting("Work/lead").record({"passId": "T-CP2.p2"}) is None
            assert not (workspaces_dir / "trees" / "T-CP2").exists()
            # Branch still preserves the checkpoint commit even though the worktree was cleaned up.
            assert "Checkpoint 1 of T-CP2" in Git(repo).out("log", "--format=%s", "kindling/T-CP2")
    finally:
        await kernel.stop()

    with SqliteLog.open(data / "work.log") as store:
        report = analyze_stores(store, None)
    assert len(report.enactments) == 1
    assert report.enactments[0].outcome == "exhausted"
    assert report.enactments[0].passes == 1
