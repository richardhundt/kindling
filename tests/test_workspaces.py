"""The worker changes files in a workspace of its task (iteration 5).

The deployment of ``agent.yml`` with the shell's script at the worker
(``scripted.ShellWorker``), and a repository of the test's own for the
project ``small``.  The agent lists and writes files, and asks what changed, through
Kindling's MCP server, which the plugin ``mcp`` starts; each call reaches
the workspace of its own task, found from the call's ``_meta``.  What the
reviewer reads is the difference that git computes.  No test reaches a
model, and no git command reaches a repository that the test did not make.
"""

from __future__ import annotations

import json
from pathlib import Path

from conftest import HERE, Deployment, until
from kindling.workspace import Git
from people import Json, Person, outcome, signed_in

SMALL = HERE / "small" / "makeup.yaml"


def trees(deployment: Deployment) -> Path:
    return deployment.data / "workspaces" / "trees"


def repository_of(deployment: Deployment) -> Path:
    return deployment.data.parent / "repository"


async def reported(rita: Person, task: str, message: str = "Patch1") -> str:
    """The patch that the worker reported for *task*, once the reviewer has a turn for it."""
    name = message.lower()

    async def look() -> str | None:
        turn = await rita.turn(task)
        found: str | None = next((template["in"][name] for template in turn["templates"] if name in template["in"]), None) if turn is not None else None
        return found

    return await until(look, f"{message} of {task}")


async def committed(person: Person, task: str, files: list[str]) -> Json:
    """The patch of *task* once it has *files*.  The plugin commits a pass
    when it reads the worker's message in the log, at its own pace, so the
    reviewer can have her turn before that (friction 024)."""

    async def look() -> Json | None:
        answer = await person.client.get(f"/workspaces/{task}/patch")
        assert answer.status_code == 200, answer.text
        found: Json = answer.json()
        return found if found["files"] == files else None

    return await until(look, f"the patch of {task} with {files}")


async def test_the_agent_writes_in_the_workspace_of_its_task_and_the_reviewer_reads_the_patch(with_shell: Deployment) -> None:
    """A file that the agent writes is in the workspace of its task and
    nowhere else; a path that leaves the workspace is refused, and the
    model sees the refusal; a write while the model decides does not run;
    each call is in the turn's trajectory; the reviewer reads the patch
    over HTTP, and the lead of ``Plan`` and the operator are refused."""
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
        patch = await reported(rita, "T-1")

        # The agent found the project's files, wrote one, and was told that the other path is outside.
        found, wrote, refused = patch.split("; ")
        assert json.loads(found.removeprefix("found ")) == ["README.md", "docs/board.md"]
        assert wrote == f"wrote {len(board)} characters to docs/board.md"
        assert refused.startswith("refused: ") and "'../outside.md' is outside the workspace" in refused

        # The file is in the workspace of T-1, and the project's own files are as they were.
        tree = trees(with_shell) / "T-1"
        assert (tree / "docs" / "board.md").read_text(encoding="utf-8") == board
        repository = repository_of(with_shell)
        assert (repository / "docs" / "board.md").read_text(encoding="utf-8") == "# The board\n"
        assert not (trees(with_shell) / "outside.md").exists() and not (tree.parent.parent / "outside.md").exists()
        # The model tried to write while it decided, and the closed tools did not run it.
        assert not (tree / "closed.txt").exists()

        # Each call of an MCP tool is in the turn's trajectory, with its arguments and its result.
        asked = {"role": "Work/worker", "keys": json.dumps({"taskId": "T-1"})}

        async def ended() -> Json | None:
            runs: list[Json] = (await rita.client.get("/trajectories", params=asked)).json()
            return runs[0] if len(runs) == 1 and runs[0]["ended"] is not None else None

        run = await until(ended, "the end of the worker's run")
        events = [one["event"] for one in run["events"]]
        calls = [event["toolCallName"] for event in events if event["type"] == "TOOL_CALL_START"]
        assert calls == ["shell_list_files", "shell_write_file", "shell_write_file", "shell_changes", "shell_write_file"]
        arguments = [event["delta"] for event in events if event["type"] == "TOOL_CALL_ARGS"]
        assert json.loads(arguments[2]) == {"path": "../outside.md", "text": "away"}
        results = [str(event["content"]) for event in events if event["type"] == "TOOL_CALL_RESULT"]
        assert "outside the workspace" in results[2]
        assert "+Each task with its state." in results[3]

        # The reviewer reads the patch that git computes: the one file, from the commit that the workspace began from.
        given = await committed(rita, "T-1", ["docs/board.md"])
        assert given["ended"] is False
        assert given["base"] == Git(repository).out("rev-parse", "main").strip()
        assert "+Each task with its state." in given["diff"] and "outside" not in given["diff"]
        # So does the lead of Work.  The lead of Plan, and the operator, who is no role of Work, are refused.
        assert (await olga.client.get("/workspaces/T-1/patch")).json() == given
        for person in (planning, oscar):
            refusal = await person.client.get("/workspaces/T-1/patch")
            assert refusal.status_code == 403 and refusal.json()["error"] == "NotOfTheTask", (person.role, refusal.text)

        # The operator sees the workspaces as a consumer of the log, beside the bridge, with nothing set aside.
        async def level() -> Json | None:
            consumers: list[Json] = (await oscar.client.get("/consumers")).json()
            mine = next(one for one in consumers if one["name"] == "workspaces")
            return mine if mine["offset"] == mine["end"] else None

        assert (await until(level, "the workspaces at the end of the log"))["set_aside"] == []


async def test_two_tasks_write_a_file_of_the_same_name_each_in_its_own_workspace(with_shell: Deployment) -> None:
    with_shell.makeup(SMALL, "small", "Small")
    async with signed_in(with_shell, "olga", "Work/lead") as olga, signed_in(with_shell, "rita") as rita:
        await olga.plan("small", "T-1", "One", "write notes.md: written for T-1", about="small:board")
        await olga.plan("small", "T-2", "Two", "write notes.md: written for T-2", about="small:stream")
        assert (await olga.assign("T-1")).status_code == 201
        assert (await olga.assign("T-2")).status_code == 201
        for task in ("T-1", "T-2"):
            patch = await reported(rita, task)
            # Each found only the project's files: not the other's notes.
            assert patch.startswith('found ["README.md", "docs/board.md"]; wrote 15 characters to notes.md'), patch
        for task in ("T-1", "T-2"):
            assert (trees(with_shell) / task / "notes.md").read_text(encoding="utf-8") == f"written for {task}"
            given = await committed(rita, task, ["notes.md"])
            assert f"+written for {task}" in given["diff"]
        assert not (repository_of(with_shell) / "notes.md").exists()


async def test_a_patch_sent_back_is_worked_on_in_the_same_workspace_and_a_take_merges_it(with_shell: Deployment) -> None:
    with_shell.makeup(SMALL, "small", "Small")
    repository = repository_of(with_shell)
    git = Git(repository)
    began = git.out("rev-parse", "main").strip()
    async with signed_in(with_shell, "olga", "Work/lead") as olga, signed_in(with_shell, "rita") as rita:
        await olga.plan("small", "T-1", "The board", "write docs/states.md: open, done", about="small:board")
        assert (await olga.assign("T-1")).status_code == 201
        await reported(rita, "T-1")
        assert (await rita.review("T-1", "Return1", {"fix1": "write docs/states.md: open, held, done; write docs/held.md: A held task waits."})).status_code == 201

        # The second pass found what the first wrote.
        patch = await reported(rita, "T-1", "Patch2")
        assert patch.startswith('found ["README.md", "docs/board.md", "docs/states.md"]; '), patch
        await committed(rita, "T-1", ["docs/held.md", "docs/states.md"])
        # Each pass is a commit of the task's branch, and the project's branch has not moved.
        assert git.out("log", "--format=%s", f"{began}..kindling/T-1").splitlines() == ["Patch2 of T-1", "Patch1 of T-1"]
        assert git.out("rev-parse", "main").strip() == began

        assert (await rita.review("T-1", "Take2", {"outcome": "done"})).status_code == 201
        assert await outcome(olga, "T-1") == "done"

        async def merged() -> str | None:
            head = git.out("rev-parse", "main").strip()
            return head if head != began else None

        await until(merged, "the merge of T-1 into main")
        # The project's branch has the change, in its files too, and the workspace has ended.
        assert git.out("show", "main:docs/states.md") == "open, held, done"
        assert (repository / "docs" / "held.md").read_text(encoding="utf-8") == "A held task waits."
        assert git.out("log", "-1", "--format=%s", "main").strip() == "Take T-1"

        async def ended() -> Json | None:
            found: Json = (await olga.client.get("/workspaces/T-1/patch")).json()
            return found if found["ended"] else None

        assert (await until(ended, "the end of the workspace of T-1"))["files"] == ["docs/held.md", "docs/states.md"]
        assert not (trees(with_shell) / "T-1").exists()
