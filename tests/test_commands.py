"""The worker runs commands in its workspace, in the container of its ask,
and the workshop runs the project's check on each sealed patch in a
container of its own (iterations 7 and 8).

Every command that runs here is one that a test wrote: in the brief of a
task, for the shell's script at the worker, or as a project's check in the
deployment's patch.  The probes of a container's rules are in
``test_container.py``; here is what the server and the workshop do with it.
"""

from __future__ import annotations

import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest
from fastmcp import Client
from mcp.types import TextContent

from conftest import DOCKER, IMAGE, RUN_LIMIT, Deployment, deployed
from kindling.sandbox import Containers, NoImage, NoSandbox, Place, deployment_of
from kindling.shell import server
from kindling.workshop import Repository, Workshop, WorkshopConfig
from kindling.workspace import Directory, Workspace
from people import Json, Person, signed_in
from test_workshop import SMALL, record, sealed, trees, values

CHECKS = (
    ("passing", "test -f docs/board.md && echo the board is there"),
    ("failing", "echo looking for docs/missing.md && test -f docs/missing.md"),
    ("slow", "echo begun && sleep 300"),
)
"""The projects of the check's test, each with its check: the test's own commands."""


class Missing(Containers):
    """A machine on which the mechanism is not there."""

    def available(self) -> bool:
        return False


async def test_the_worker_runs_commands_in_its_workspace(with_shell: Deployment) -> None:
    """The agent with the model of the tests calls ``shell_run``: the
    command runs in its task's workspace, in the container of the ask, and
    the model sees its exit status and its output.  A command at its time
    limit is ended with every process of the container, and the model is
    told.  Each call is in the turn's trajectory with the command and its
    output.  When the ask has ended, its container is gone."""
    with_shell.makeup(SMALL, "small", "Small")
    brief = "; ".join(
        [
            "write docs/board.md: # The board, changed",
            "run cat docs/board.md && echo && echo ran > ran.txt && ls",
            "run echo $$ > waited.pid && sleep 300",
        ]
    )
    async with signed_in(with_shell, "olga", "Work/lead") as olga, signed_in(with_shell, "rita") as rita:
        await olga.plan("small", "T-1", "The board", brief, about="small:board")
        assert (await olga.assign("T-1")).status_code == 201
        take = await sealed(rita, "T-1")
        workspace, found, wrote, ran, ended = take["in"]["patch"].split("; ")
        assert (workspace, wrote) == ("in kindling/T-1", "wrote 20 characters to docs/board.md")
        assert ran == "exit status 0\n# The board, changed\nREADME.md\ndocs\nran.txt\n", ran
        assert ended == f"ended: the command did not finish within {RUN_LIMIT:g} seconds, and it was ended with every process in its container\n", ended

        # What the command wrote is in the workspace, and committed with the patch; the ask's container is gone.
        tree = trees(with_shell) / "T-1"
        assert (tree / "ran.txt").read_text(encoding="utf-8") == "ran\n"
        assert (tree / "waited.pid").exists()
        assert take["in"]["check"] == "none"
        assert await with_shell.containers.names() == []

        # Each call of run is in the trajectory, with the command and what it gave.
        asked = {"role": "Work/worker", "keys": json.dumps({"passId": "T-1.p1"})}
        [run] = (await rita.client.get("/trajectories", params=asked)).json()
        events = [one["event"] for one in run["events"]]
        calls = [event["toolCallName"] for event in events if event["type"] == "TOOL_CALL_START"]
        assert calls == ["shell_list_files", "shell_write_file", "shell_run", "shell_run", "shell_changes", "shell_write_file"]
        arguments = [json.loads(event["delta"]) for event in events if event["type"] == "TOOL_CALL_ARGS"]
        assert arguments[2] == {"command": "cat docs/board.md && echo && echo ran > ran.txt && ls"}
        results = [str(event["content"]) for event in events if event["type"] == "TOOL_CALL_RESULT"]
        assert "exit status 0" in results[2] and "# The board, changed" in results[2]
        assert results[3].startswith("ended: the command did not finish")


@pytest.fixture
async def with_checks(tmp_path: Path) -> AsyncIterator[Deployment]:
    """The deployment of ``tinderbox.yml``, the function at the worker, and
    three projects more that share the repository, each with a check."""
    async with deployed(tmp_path / "data", checks=CHECKS) as made:
        yield made


async def checked(person: Person, task: str, commit: str) -> Json:
    answer = await person.client.get(f"/workspaces/{task}/check", params={"commit": commit})
    assert answer.status_code == 200, answer.text
    found: Json = answer.json()
    return found


async def test_a_sealed_patch_carries_the_result_of_the_project_s_check(with_checks: Deployment) -> None:
    """``passed`` for a check that passes, ``failed`` for one that fails
    and for one that is ended at its time limit, ``none`` for a project
    without a check.  The reviewer reads each check's output by its
    commit; the lead of ``Plan`` and the operator are refused."""
    async with (
        signed_in(with_checks, "olga", "Work/lead") as olga,
        signed_in(with_checks, "olga", "Plan/lead") as planning,
        signed_in(with_checks, "rita") as rita,
        signed_in(with_checks, "oscar") as oscar,
    ):
        tasks = {"passing": "T-1", "failing": "T-2", "slow": "T-3", "small": "T-4"}
        for project, task in tasks.items():
            await olga.client.put(f"/entities/Project/{project}", json={"project_id": project, "name": project})
            await olga.plan(project, task, f"A task of {project}", "The function at the worker answers at once.")
            assert (await olga.assign(task)).status_code == 201
        said: dict[str, Json] = {}
        for project, task in tasks.items():
            take = await sealed(rita, task)
            said[project] = take["in"]
        assert {project: given["check"] for project, given in said.items()} == {"passing": "passed", "failing": "failed", "slow": "failed", "small": "none"}
        # The reviewer's record has the result beside the commit.
        held = values(await record(rita, "T-1"))
        assert (held["commit"], held["check"]) == (said["passing"]["commit"], "passed")

        passing = await checked(rita, "T-1", said["passing"]["commit"])
        assert (passing["result"], passing["status"], passing["check"]) == ("passed", 0, dict(CHECKS)["passing"])
        assert passing["output"] == "exit status 0\nthe board is there\n"
        failing = await checked(rita, "T-2", said["failing"]["commit"])
        assert (failing["result"], failing["output"]) == ("failed", "exit status 1\nlooking for docs/missing.md\n")
        slow = await checked(rita, "T-3", said["slow"]["commit"])
        assert (slow["result"], slow["status"]) == ("failed", None)
        assert slow["output"].startswith("ended: the command did not finish within 3 seconds") and slow["output"].endswith("begun\n"), slow
        # A project without a check has no output to read; the lead of Work reads one too; the others are refused.
        assert (await rita.client.get("/workspaces/T-4/check", params={"commit": said["small"]["commit"]})).status_code == 404
        assert (await checked(olga, "T-1", said["passing"]["commit"])) == passing
        for person in (planning, oscar):
            refusal = await person.client.get("/workspaces/T-1/check", params={"commit": said["passing"]["commit"]})
            assert refusal.status_code == 403 and refusal.json()["error"] == "NotOfTheTask", (person.role, refusal.text)
        # Each check's worktree is gone; the task's own workspace is as the worker left it.
        assert sorted(path.name for path in (with_checks.data / "workspaces" / "checks" / "T-1").iterdir()) == [f"{said['passing']['commit']}.json"]


# -- the server and the workshop, without the mechanism ----------------------------------


def a_workspace(tmp_path: Path) -> Directory:
    """A directory of workspaces with one, of the task T-1, a plain
    directory with a file: the tests below do not need git."""
    directory = Directory(tmp_path / "workspaces")
    tree = directory.tree("T-1")
    tree.mkdir(parents=True)
    (tree / "notes.md").write_text("notes\n", encoding="utf-8")
    directory.put(Workspace(task="T-1", project="small", repository=str(tmp_path), target="main", branch="kindling/T-1", base="0" * 40, tree=str(tree)))
    return directory


TURN = {"tinderbox": {"protocol": "Work", "role": "worker", "keys": {"passId": "T-1.p1"}}}


async def test_without_the_mechanism_the_server_has_no_run_tool(tmp_path: Path) -> None:
    """With Docker, ``run`` runs the command in the container of the task,
    found by its name; with none of the ask's, the model is told.  With the
    mechanism reported missing, by a subclass, there is no ``run``."""
    directory = a_workspace(tmp_path)
    containers = Containers(deployment_of(directory.root), DOCKER)
    async with Client(server(directory, containers, RUN_LIMIT)) as client:
        assert "run" in {tool.name for tool in await client.list_tools()}
        absent = await client.call_tool("run", {"command": "cat notes.md"}, meta=TURN, raise_on_error=False)
        [said] = absent.content
        assert absent.is_error and isinstance(said, TextContent) and "this turn has no container to run commands in" in said.text, said
        await containers.start(containers.name("work", "T-1"), IMAGE, Place(directory.tree("T-1"), tmp_path))
        try:
            done = await client.call_tool("run", {"command": "cat notes.md"}, meta=TURN)
        finally:
            await containers.remove(containers.name("work", "T-1"))
        [said] = done.content
        assert isinstance(said, TextContent) and said.text == "exit status 0\nnotes\n", said
    async with Client(server(directory, Missing(deployment_of(directory.root), DOCKER), RUN_LIMIT)) as client:
        assert {tool.name for tool in await client.list_tools()} == {"list_files", "grep_files", "read_file", "edit_file", "write_file", "changes"}


def test_without_the_mechanism_or_the_image_a_project_with_a_check_fails_the_workshop() -> None:
    missing = Missing("test", DOCKER)
    unchecked = Workshop(WorkshopConfig(role="Work/workshop", image=IMAGE, repositories={"small": Repository(path="small")}))
    assert unchecked.confined(missing) is False
    checked = Workshop(WorkshopConfig(role="Work/workshop", image=IMAGE, repositories={"small": Repository(path="small"), "big": Repository(path="big", check="true")}))
    with pytest.raises(NoSandbox, match="the projects big name a check"):
        checked.confined(missing)
    there = Containers("test", DOCKER)
    assert checked.confined(there) is True
    absent = Workshop(WorkshopConfig(role="Work/workshop", image="kindling-test-absent:none", repositories={"small": Repository(path="small")}))
    with pytest.raises(NoImage, match="kindling-test-absent:none"):
        absent.confined(there)
    bare = Workshop(WorkshopConfig(role="Work/workshop", repositories={"big": Repository(path="big", check="true")}))
    with pytest.raises(NoImage, match="the projects big name a check and no image"):
        bare.confined(there)


async def test_shell_run_head_tail_log_and_async_detach(tmp_path: Path) -> None:
    """``shell_run`` keeps both head and tail of long output while saving the
    full output to ``/tmp/kindling-run-<n>.log``, and ``async_after_ms``
    detaches slow commands cleanly with ``pid`` + ``log`` instead of killing."""
    directory = a_workspace(tmp_path)
    containers = Containers(deployment_of(directory.root), DOCKER)
    name = containers.name("work", "T-1")
    await containers.start(name, IMAGE, Place(directory.tree("T-1"), tmp_path))
    try:
        async with Client(server(directory, containers, 15.0)) as client:
            # 1. Long synchronous command: head + tail inline AND full log persisted in /tmp.
            long_cmd = "i=0; while [ $i -lt 2500 ]; do echo row-$i-payload; i=$((i+1)); done"
            long_res = await client.call_tool(
                "run",
                {"command": long_cmd, "description": "generate 2500 lines"},
                meta=TURN,
            )
            [long_said] = long_res.content
            assert isinstance(long_said, TextContent)
            text = long_said.text
            assert text.startswith("exit status 0\n")
            assert "row-0-payload" in text
            assert "row-2499-payload" in text
            assert "/tmp/kindling-run-1.log" in text
            # Verify the omitted middle is genuinely readable in the container log file!
            mid_res = await client.call_tool(
                "run",
                {"command": "grep -c '^row-1200-payload$' /tmp/kindling-run-1.log", "description": "check middle row in saved log"},
                meta=TURN,
            )
            [mid_said] = mid_res.content
            assert isinstance(mid_said, TextContent) and mid_said.text == "exit status 0\n1\n", mid_said.text

            # 2. Fast command with async_after_ms completes synchronously with exact exit code.
            fast_res = await client.call_tool(
                "run",
                {"command": "echo fast-done; exit 7", "description": "fast async-capable check", "async_after_ms": 5000},
                meta=TURN,
            )
            [fast_said] = fast_res.content
            assert isinstance(fast_said, TextContent)
            assert fast_said.text.startswith("exit status 7\nfast-done\n"), fast_said.text

            # 3. Slow command with async_after_ms detaches instead of killing, returning pid + log path.
            slow_res = await client.call_tool(
                "run",
                {
                    "command": "echo started-bg; sleep 1.5; echo finished-bg",
                    "description": "slow command that detaches",
                    "async_after_ms": 400,
                },
                meta=TURN,
            )
            [slow_said] = slow_res.content
            assert isinstance(slow_said, TextContent)
            bg_text = slow_said.text
            assert bg_text.startswith("backgrounded: command is still running"), bg_text
            assert "pid: " in bg_text and "log: /tmp/kindling-run-" in bg_text, bg_text
            log_line = next(line for line in bg_text.splitlines() if line.startswith("log: "))
            bg_log = log_line.split("log: ", 1)[1].strip()

            # Poll until the detached command writes its exit file, then verify output & exit status 0.
            poll_res = await client.call_tool(
                "run",
                {"command": f'i=0; while [ ! -f "{bg_log}.exit" ] && [ $i -lt 50 ]; do sleep 0.1; i=$((i+1)); done; cat "{bg_log}.exit"; cat "{bg_log}"'},
                meta=TURN,
            )
            [poll_said] = poll_res.content
            assert isinstance(poll_said, TextContent)
            assert "0\nstarted-bg\nfinished-bg\n" in poll_said.text, poll_said.text
    finally:
        await containers.remove(name)

