"""The workshop prepares a task's workspace, seals each patch and merges a
take, each in a turn of the role ``Work/workshop``, and says each failure
in a message of ``Work`` (iterations 6 and 9).

Most tests run the deployment of ``agent.yml`` with the shell's script at
the worker (``scripted.ShellWorker``) and the repository that the test
makes for the projects of ``conftest.PROJECTS``.  The worker's agent lists
and writes files through Kindling's MCP server, which finds its task from
``passId`` in each call's ``_meta``.  One test asks the workshop's actor
itself, on a host of the test's own.  No test reaches a model, and no git
command reaches a repository that the test did not make.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from charter.engine import Engine

from tinderbox.host import Host, MemoryState, SubmitResult
from tinderbox.log import SqliteLog
from tinderbox.runtime import load_protocol

from conftest import APP, DOCKER, HERE, IMAGE, Deployment, repository, until
from kindling.sandbox import Containers, Ran, deployment_of
from kindling.workshop import Bench, Repository
from kindling.workspace import Directory, Git, pass_id
from people import Json, Person, of_task, outcome, sent, signed_in

SMALL = HERE / "small" / "makeup.yaml"
WORK = load_protocol(APP / "protocols" / "work.protocol.json")


def trees(deployment: Deployment) -> Path:
    return deployment.data / "workspaces" / "trees"


async def sealed(rita: Person, task: str, attempt: int = 1) -> Json:
    """The reviewer's turn of *task* pass *attempt* once the workshop has
    sealed its patch: the template of ``Take``, whose ``in`` has ``patch``,
    ``commit`` and ``check``."""

    async def look() -> Json | None:
        turn = await rita.turn(task, attempt)
        found: Json | None = next((template for template in turn["templates"] if template["message"] == "Take"), None) if turn is not None else None
        return found

    return await until(look, f"Sealed of {task} pass {attempt} in rita's turn")


async def record(person: Person, task: str, attempt: int = 1) -> list[Json]:
    """The cells of *person*'s record of pass *attempt* of *task*."""
    answer = await person.client.get("/record", params={"keys": json.dumps({"passId": pass_id(task, attempt)})})
    assert answer.status_code == 200, answer.text
    cells: list[Json] = answer.json()["cells"]
    return cells


def values(cells: list[Json]) -> Json:
    return {name: value for cell in cells for name, value in cell["values"].items()}


def messages(cells: list[Json]) -> list[str]:
    return [message for cell in cells for message in cell["messages"]]


async def ended(lead: Person, task: str, message: str, attempt: int = 1) -> Json:
    """The values of the lead's record of pass *attempt* of *task* once
    *message* of the workshop is in it."""

    async def look() -> Json | None:
        answer = await lead.client.get("/record", params={"keys": json.dumps({"passId": pass_id(task, attempt)})})
        if answer.status_code != 200:
            return None
        cells: list[Json] = answer.json()["cells"]
        return values(cells) if message in messages(cells) else None

    return await until(look, f"{message} of {task} pass {attempt} in the lead's record")


async def test_the_worker_begins_after_ready_and_writes_in_its_workspace(with_shell: Deployment) -> None:
    """The worker's first turn comes after ``Ready``, and its record has
    the workspace's reference, the task's branch.  A file that it writes is
    in the workspace of its task and nowhere else; a path that leaves the
    workspace is refused, and the model sees it; a write while the model
    decides does not run; each call is in the turn's trajectory.  The
    reviewer's turn has the commit's id of the sealed patch, and the
    patch's route gives the difference up to it; the lead of ``Plan`` and
    the operator are refused."""
    with_shell.makeup(SMALL, "small", "Small")
    async with (
        signed_in(with_shell, "olga", "Work/lead") as olga,
        signed_in(with_shell, "olga", "Plan/lead") as planning,
        signed_in(with_shell, "rita") as rita,
        signed_in(with_shell, "oscar") as oscar,
    ):
        board = "# The board\n\nEach task with its state."
        await olga.plan("small", "T-1", "The board", f"write docs/board.md: {board}; write ../outside.md: away", about="small:board")
        assert (await olga.assign("T-1")).status_code == 201
        take = await sealed(rita, "T-1")

        # The worker was asked once, after Ready, and its record named the workspace: the script's patch says which.
        workspace, found, wrote, refused = take["in"]["patch"].split("; ")
        assert workspace == "in kindling/T-1"
        assert json.loads(found.removeprefix("found ")) == ["README.md", "docs/board.md"]
        assert wrote == f"wrote {len(board)} characters to docs/board.md"
        assert refused.startswith("refused: ") and "'../outside.md' is outside the workspace" in refused
        entries = await olga.entries(16, task="T-1")
        assert sent(entries) == ["Assign", "Ready", "Specified", "Mapped", "Critiqued", "Approved", "Patch", "Sealed"]

        # The file is in the workspace of T-1, and the project's own files are as they were.
        tree = trees(with_shell) / "T-1"
        assert (tree / "docs" / "board.md").read_text(encoding="utf-8") == board
        assert (with_shell.repository / "docs" / "board.md").read_text(encoding="utf-8") == "# The board\n"
        assert not (trees(with_shell) / "outside.md").exists() and not (tree.parent.parent / "outside.md").exists()
        # The model tried to write while it decided, and the closed tools did not run it.
        assert not (tree / "closed.txt").exists()

        # Each call of an MCP tool is in the turn's trajectory, with its arguments and its result; one run, one ask.
        asked = {"role": "Work/worker", "keys": json.dumps({"passId": "T-1.p1"})}
        [run] = (await rita.client.get("/trajectories", params=asked)).json()
        events = [one["event"] for one in run["events"]]
        calls = [event["toolCallName"] for event in events if event["type"] == "TOOL_CALL_START"]
        assert calls == ["shell_list_files", "shell_write_file", "shell_write_file", "shell_changes", "shell_write_file"]
        arguments = [event["delta"] for event in events if event["type"] == "TOOL_CALL_ARGS"]
        assert json.loads(arguments[2]) == {"path": "../outside.md", "text": "away"}
        results = [str(event["content"]) for event in events if event["type"] == "TOOL_CALL_RESULT"]
        assert "outside the workspace" in results[2]
        assert "+Each task with its state." in results[3]

        # The reviewer's turn has the commit's id, and it is the last commit of the task's branch.
        commit = take["in"]["commit"]
        git = Git(with_shell.repository)
        assert commit == git.head("kindling/T-1") and git.out("log", "-1", "--format=%s", commit).strip() == "Patch 1 of T-1"
        # The patch up to it: the one file, from the commit that the workspace began from.
        answer = await rita.client.get("/workspaces/T-1/patch", params={"commit": commit})
        assert answer.status_code == 200, answer.text
        given = answer.json()
        assert (given["head"], given["files"], given["ended"]) == (commit, ["docs/board.md"], False)
        assert given["base"] == git.head("main")
        assert "+Each task with its state." in given["diff"] and "outside" not in given["diff"]
        # So does the lead of Work.  A commit that is not of the branch is 404.  The lead of Plan, and the operator, are refused.
        assert (await olga.client.get("/workspaces/T-1/patch", params={"commit": commit})).json() == given
        assert (await olga.client.get("/workspaces/T-1/patch", params={"commit": "--all"})).status_code == 404
        for person in (planning, oscar):
            refusal = await person.client.get("/workspaces/T-1/patch")
            assert refusal.status_code == 403 and refusal.json()["error"] == "NotOfTheTask", (person.role, refusal.text)

        # No consumer of Kindling's follows the log: the bridge is the one there is.
        assert [one["name"] for one in (await oscar.client.get("/consumers")).json()] == ["bridge"]


async def test_a_project_with_no_repository_and_a_task_that_names_no_branch_are_unavailable(deployment: Deployment) -> None:
    """The workshop cannot make the workspace: it says so to the lead with
    the reason, and the task ends as not done, with its ``outcome`` bound.
    Nobody is asked to work on it."""
    async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
        await olga.client.put("/entities/Project/P-9", json={"project_id": "P-9", "name": "Elsewhere"})
        await olga.plan("P-9", "T-9", "Nowhere", "A task of a project with no repository")
        await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Kindling"})
        await olga.plan("P-1", "T..1", "Two dots", "A task whose id cannot name a branch")
        for task, why in (("T-9", "the project P-9 has no repository in this deployment"), ("T..1", "cannot name a branch")):
            assert (await olga.assign(task)).status_code == 201
            said = await ended(olga, task, "Unavailable")
            assert why in said["reason"] and said["outcome"] == "not_done", said
            assert messages(await record(olga, task)) == ["Assign", "Unavailable"]
            assert await outcome(olga, task) == "not_done"
            assert why in (await olga.task(task))["reason"]
        # Neither reached the worker or the reviewer, and nothing was parked.
        assert sent(await olga.entries(4, task="T-9")) == ["Assign", "Unavailable"]
        assert await rita.turn("T-9") is None
        assert (await olga.client.get("/parked")).json() == []
        assert not (deployment.data / "workspaces" / "trees").exists()


async def test_each_sealed_patch_is_a_commit_in_the_reviewer_s_record_and_a_take_is_merged(with_shell: Deployment) -> None:
    """A patch sent back is worked on in the same workspace in the next pass;
    each pass is a commit, whose id the reviewer's record for that pass has,
    and the route gives the difference up to each.  The take is merged into
    ``main``: ``Merged``, with the merge's commit, and the workspace has ended."""
    with_shell.makeup(SMALL, "small", "Small")
    git = Git(with_shell.repository)
    began = git.head("main")
    async with signed_in(with_shell, "olga", "Work/lead") as olga, signed_in(with_shell, "rita") as rita:
        await olga.plan("small", "T-1", "The board", "write docs/states.md: open, done", about="small:board")
        assert (await olga.assign("T-1")).status_code == 201
        await sealed(rita, "T-1", attempt=1)
        assert (await rita.review("T-1", "Return", {"fix": "write docs/states.md: open, held, done; write docs/held.md: A held task waits."}, attempt=1)).status_code == 201

        # The second pass found what the first wrote.
        take = await sealed(rita, "T-1", attempt=2)
        assert take["in"]["patch"].startswith('in kindling/T-1; found ["README.md", "docs/board.md", "docs/states.md"]; '), take
        # The reviewer's record for each pass has that pass's sealed commit, and each is a commit of the branch.
        first = values(await record(rita, "T-1", attempt=1))["commit"]
        second = values(await record(rita, "T-1", attempt=2))["commit"]
        assert git.out("log", "--format=%H %s", f"{began}..kindling/T-1").splitlines() == [f"{second} Patch 2 of T-1", f"{first} Patch 1 of T-1"]
        for commit, files in ((first, ["docs/states.md"]), (second, ["docs/held.md", "docs/states.md"])):
            given = (await rita.client.get("/workspaces/T-1/patch", params={"commit": commit})).json()
            assert (given["head"], given["files"]) == (commit, files)
        assert "+open, done" in (await rita.client.get("/workspaces/T-1/patch", params={"commit": first})).json()["diff"]
        # The project's branch has not moved.
        assert git.head("main") == began

        assert (await rita.take("T-1", attempt=2)).status_code == 201
        said = await ended(olga, "T-1", "Merged", attempt=2)
        assert said["outcome"] == "done" and said["merge"] == git.head("main")
        assert await outcome(olga, "T-1") == "done"
        # The project's branch has the change, in its files too, by a merge of the taken commit.
        assert git.out("log", "-1", "--format=%s %P", "main").strip() == f"Take T-1 {began} {second}"
        assert git.out("show", "main:docs/states.md") == "open, held, done"
        assert (with_shell.repository / "docs" / "held.md").read_text(encoding="utf-8") == "A held task waits."
        assert messages(await record(olga, "T-1", attempt=1)) == ["Assign", "Returned"]
        assert messages(await record(olga, "T-1", attempt=2)) == ["Assign", "Merged"]
        # The workspace has ended; its patch is still read.
        given = (await olga.client.get("/workspaces/T-1/patch")).json()
        assert (given["ended"], given["files"]) == (True, ["docs/held.md", "docs/states.md"])
        assert not (trees(with_shell) / "T-1").exists()


async def test_two_tasks_write_one_file_and_the_second_take_cannot_be_merged(with_shell: Deployment) -> None:
    """Two tasks are worked at once, each in its own workspace, and each
    writes a file of one name.  The first take is merged.  The second
    conflicts with it: ``MergeFailed`` with git's reason, the task ends as
    not done, and the project's branch has not moved."""
    with_shell.makeup(SMALL, "small", "Small")
    git = Git(with_shell.repository)
    async with signed_in(with_shell, "olga", "Work/lead") as olga, signed_in(with_shell, "rita") as rita:
        await olga.plan("small", "T-1", "One", "write notes.md: written for T-1", about="small:board")
        await olga.plan("small", "T-2", "Two", "write notes.md: written for T-2", about="small:stream")
        assert (await olga.assign("T-1")).status_code == 201
        assert (await olga.assign("T-2")).status_code == 201
        for task in ("T-1", "T-2"):
            take = await sealed(rita, task)
            # Each found only the project's files: not the other's notes.
            assert take["in"]["patch"].startswith(f'in kindling/{task}; found ["README.md", "docs/board.md"]; wrote 15 characters to notes.md'), take
            assert (trees(with_shell) / task / "notes.md").read_text(encoding="utf-8") == f"written for {task}"
            given = (await rita.client.get(f"/workspaces/{task}/patch", params={"commit": take["in"]["commit"]})).json()
            assert f"+written for {task}" in given["diff"]
        assert not (with_shell.repository / "notes.md").exists()

        assert (await rita.take("T-1", attempt=1)).status_code == 201
        assert (await ended(olga, "T-1", "Merged"))["outcome"] == "done"
        merged = git.head("main")
        assert (with_shell.repository / "notes.md").read_text(encoding="utf-8") == "written for T-1"

        assert (await rita.take("T-2", attempt=1)).status_code == 201
        said = await ended(olga, "T-2", "MergeFailed")
        assert said["outcome"] == "not_done" and "git did not merge" in said["reason"] and "notes.md" in said["reason"], said
        assert await outcome(olga, "T-2") == "not_done"
        # The project's branch has not moved, and its working tree is clean.
        assert git.head("main") == merged
        assert git.out("status", "--porcelain") == ""
        assert (with_shell.repository / "notes.md").read_text(encoding="utf-8") == "written for T-1"
        assert not (trees(with_shell) / "T-2").exists()


async def test_an_ask_that_failed_leaves_nothing_for_the_next(with_shell: Deployment) -> None:
    """The worker's first ask writes a file and gives no message; the turn
    is asked again, and that ask finds the workspace at its last commit:
    the file is gone, and it writes it again."""
    with_shell.makeup(SMALL, "small", "Small")
    async with signed_in(with_shell, "olga", "Work/lead") as olga, signed_in(with_shell, "rita") as rita:
        await olga.plan("small", "T-1", "The board", "write docs/kept.md: kept; fail once", about="small:board")
        assert (await olga.assign("T-1")).status_code == 201
        take = await sealed(rita, "T-1")
        # The second ask found the project's files and not the first ask's.
        assert take["in"]["patch"].startswith('in kindling/T-1; found ["README.md", "docs/board.md"]; wrote 4 characters to docs/kept.md'), take
        asked = {"role": "Work/worker", "keys": json.dumps({"passId": "T-1.p1"})}
        runs = (await rita.client.get("/trajectories", params=asked)).json()
        assert len(runs) == 2
        first = [str(event["event"]["content"]) for event in runs[0]["events"] if event["event"]["type"] == "TOOL_CALL_RESULT"]
        assert first[1] == "wrote 4 characters to docs/kept.md"
        assert (await olga.client.get("/parked")).json() == []
        assert {of_task(entry) for entry in await olga.entries(10, task="T-1")} == {"T-1"}


# -- the workshop's actor, asked twice -----------------------------------------------


class Counted(Containers):
    """The containers, counting the commands that they ran."""

    runs = 0

    async def run(self, name: str, command: str, cwd: Path, limit: float) -> Ran:
        self.runs += 1
        return await super().run(name, command, cwd, limit)


def word(submitted: SubmitResult) -> str:
    said: str = submitted["outcome"]["outcome"]
    return said


async def test_the_workshop_asked_twice_for_a_turn_does_its_work_once(tmp_path: Path) -> None:
    """A turn of the workshop that is asked again, as after a transient
    failure or a restart of its plugin, finds what the first ask did: the
    same worktree, the same commit, the same merge; and gives the same
    message."""
    project = repository(tmp_path / "repository")
    git = Git(project)
    containers = Counted(deployment_of(tmp_path / "workspaces"), DOCKER)
    bench = Bench(Directory(tmp_path / "workspaces"), {"small": Repository(path=str(project), check="test -f notes.md")}, tmp_path, containers, 10.0, IMAGE, passes=2)
    host = Host(SqliteLog.create(tmp_path / "work.log"), [(WORK, role) for role in ("lead", "workshop", "specifier", "explorer", "challenger", "readiness", "worker", "reviewer")], MemoryState())
    hash = WORK.content_hash
    keys = {"passId": "T-1.p1"}

    async def twice(role: str) -> Any:
        turn = host.turn(hash, role, keys)
        assert turn is not None
        first, second = await bench(turn), await bench(turn)
        assert first == second
        assert word(host.submit(role, first)) == "accepted"
        return first

    def send(role: str, message: str, values: dict[str, Any]) -> None:
        turn = host.turn(hash, role, keys) if message != "Assign" else host.opening(hash, role)
        assert turn is not None
        [template] = [template for template in turn["templates"] if template["message"] == message]
        assert word(host.submit(role, Engine.fill(template, values))) == "accepted"

    send(
        "lead",
        "Assign",
        {"passId": "T-1.p1", "taskId": "T-1", "projectId": "small", "title": "One", "brief": "One thing", "assignedBy": "olga", "attempt": 1, "priorCommit": "", "priorFix": ""},
    )
    ready = await twice("workshop")
    assert (ready["message"], ready["out"]) == ("Ready", {"workspace": "kindling/T-1"})
    assert git.out("worktree", "list").count("kindling/T-1") == 1

    send("specifier", "Specified", {"spec": "notes spec"})
    send("explorer", "Mapped", {"dossier": "notes dossier"})
    send("challenger", "Critiqued", {"critique": "ok"})
    send("readiness", "Approved", {"reviewNotes": "ok"})
    (tmp_path / "workspaces" / "trees" / "T-1" / "notes.md").write_text("one", encoding="utf-8")
    send("worker", "Patch", {"patch": "notes"})
    sealed_msg = await twice("workshop")
    assert sealed_msg["out"]["commit"] == git.head("kindling/T-1")
    assert git.out("rev-list", "--count", "main..kindling/T-1").strip() == "1"
    # The check ran once, on the sealed commit, and its worktree is gone.
    assert (sealed_msg["out"]["check"], containers.runs) == ("passed", 1)
    # The check's container is gone with its ask.
    assert await containers.names() == []
    assert [line.split()[0] for line in git.out("worktree", "list").splitlines()][1:] == [str((tmp_path / "workspaces" / "trees" / "T-1").resolve())]

    send("reviewer", "Take", {"taken": sealed_msg["out"]["commit"]})
    merged = await twice("workshop")
    assert (merged["message"], merged["out"]) == ("Merged", {"merge": git.head("main"), "outcome": "done"})
    assert git.out("rev-list", "--count", "--merges", "main").strip() == "1"
