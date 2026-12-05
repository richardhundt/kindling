"""The sandbox, rule by rule, on this machine (iteration 7).

Each test runs a command that the test wrote through ``kindling.sandbox``
in a place that the test made.  Every target of a probe that should be
refused is one that the test made too: a file that it wrote in a directory
that the profile denies, a path in its own temporary directory, a listener
that it opened on ``127.0.0.1``.  The home that is denied is a directory of
the test's own, given to the sandbox as its home; a real deployment gives
the user's.  A probe says only whether a read worked, never what it read.
"""

from __future__ import annotations

import asyncio
import os
import socket
import tempfile
from dataclasses import dataclass
from pathlib import Path

import pytest

from conftest import repository
from kindling.sandbox import NoSandbox, Place, Sandbox
from kindling.workspace import Git

LIMIT = 10.0


@dataclass
class Made:
    """What one test made: a home that is denied, with a repository and a
    toolchain in it; a data directory that is denied, with a key and two
    tasks' worktrees; and a directory outside both."""

    root: Path
    home: Path
    repository: Path
    data: Path
    key: Path
    mine: Place
    other: Path
    outside: Path

    def sandbox(self, *readable: Path) -> Sandbox:
        return Sandbox(home=self.home, denied=[self.data], readable=readable)


def worktree(repository: Path, trees: Path, task: str) -> Path:
    tree = trees / task
    tree.parent.mkdir(parents=True, exist_ok=True)
    Git(repository).run("worktree", "add", "-q", "-b", f"kindling/{task}", str(tree), "main")
    return tree


@pytest.fixture
def made(tmp_path: Path) -> Made:
    root = tmp_path.resolve()
    home = root / "home"
    project = repository(home / "repository")
    (home / "secret.txt").write_text("written by the test, to be refused\n", encoding="utf-8")
    (home / "toolchain").mkdir()
    (home / "toolchain" / "tool.txt").write_text("written by the test, named back\n", encoding="utf-8")
    data = root / "data"
    key = data / "keys" / "oscar"
    key.parent.mkdir(parents=True)
    key.write_text("written by the test, to be refused\n", encoding="utf-8")
    trees = data / "workspaces" / "trees"
    tree = worktree(project, trees, "T-1")
    other = worktree(project, trees, "T-2") / "other.md"
    other.write_text("written by the test, another task's\n", encoding="utf-8")
    outside = root / "outside"
    outside.mkdir()
    mine = Place(workspace=tree, scratch=data / "workspaces" / "scratch" / "T-1", repository=project)
    return Made(root=root, home=home, repository=project, data=data, key=key, mine=mine, other=other, outside=outside)


def readable(path: Path) -> str:
    """A probe that says whether *path* can be read, and nothing of what is in it."""
    return f"cat '{path}' > /dev/null 2>&1 && echo READABLE || echo DENIED"


async def test_the_workspace_is_readable_and_writable(made: Made) -> None:
    ran = await made.sandbox().run("mkdir -p docs && echo made > docs/made.txt && cat docs/made.txt && " + readable(made.mine.workspace / "README.md"), made.mine, LIMIT)
    assert (ran.status, ran.output) == (0, "made\nREADABLE\n"), ran
    assert (made.mine.workspace / "docs" / "made.txt").read_text(encoding="utf-8") == "made\n"


async def test_a_write_outside_the_workspace_is_refused(made: Made) -> None:
    """Outside the place, in the repository, in git's own files of the
    workspace, in another task's workspace and in a directory under
    ``/tmp``: each a path that the test made, and none written."""
    with tempfile.TemporaryDirectory(dir="/private/tmp") as made_in_tmp:
        targets = [made.outside / "written.txt", made.repository / "written.txt", made.other.parent / "written.txt", Path(made_in_tmp) / "written.txt"]
        probes = [f"(echo x > '{target}') 2>/dev/null && echo WROTE || echo DENIED" for target in targets]
        git_file = "(echo x >> .git) 2>/dev/null && echo WROTE || echo DENIED"
        ran = await made.sandbox().run(" ; ".join([*probes, git_file]), made.mine, LIMIT)
        assert ran.output.split() == ["DENIED"] * 5, ran
        assert not any(target.exists() for target in targets)
    # The scratch directory is the command's own, and so are its home and its temporary directory.
    ran = await made.sandbox().run('echo x > "$HOME/h.txt" && echo x > "$TMPDIR/t.txt" && echo WROTE', made.mine, LIMIT)
    assert ran.output == "WROTE\n", ran
    assert (made.mine.scratch / "home" / "h.txt").exists() and (made.mine.scratch / "tmp" / "t.txt").exists()


async def test_a_denied_read_is_refused_and_a_later_rule_wins(made: Made) -> None:
    """The home and the data directory are denied; the workspace, inside
    the denied data directory, and the repository, inside the denied home,
    are readable again because their rule comes later; so is a path that
    the deployment names, and the rest of the home stays denied."""
    toolchain = made.home / "toolchain"
    probes = [
        readable(made.home / "secret.txt"),
        readable(made.key),
        readable(made.other),
        f"ls '{made.other.parent}' > /dev/null 2>&1 && echo READABLE || echo DENIED",
        # The directory of all the worktrees: its metadata is allowed, so that git finds the way up, and not what it holds.
        f"ls '{made.other.parent.parent}' > /dev/null 2>&1 && echo READABLE || echo DENIED",
        f"ls '{made.home}' > /dev/null 2>&1 && echo READABLE || echo DENIED",
        readable(made.mine.workspace / "README.md"),
        readable(made.repository / "README.md"),
        readable(toolchain / "tool.txt"),
    ]
    ran = await made.sandbox(toolchain).run(" ; ".join(probes), made.mine, LIMIT)
    assert ran.output.split() == ["DENIED"] * 6 + ["READABLE"] * 3, ran
    # Without the named path, the toolchain is the home's, and denied.
    ran = await made.sandbox().run(readable(toolchain / "tool.txt"), made.mine, LIMIT)
    assert ran.output == "DENIED\n", ran


async def test_a_denied_file_cannot_be_linked_into_the_workspace(made: Made) -> None:
    """A hard link in the workspace to a file of the denied home would be
    read by whatever reads the workspace without the sandbox: the server's
    tools, the workshop's commit.  It is not made, and neither is a link to
    a key of the data directory."""
    probes = [f"ln '{source}' linked-{number}.txt 2>/dev/null && echo LINKED || echo DENIED" for number, source in enumerate((made.home / "secret.txt", made.key, made.other))]
    ran = await made.sandbox().run(" ; ".join(probes), made.mine, LIMIT)
    assert ran.output.split() == ["DENIED"] * 3, ran
    assert not any((made.mine.workspace / f"linked-{number}.txt").exists() for number in range(3))


async def test_git_reads_the_worktree_with_the_repository_read_only(made: Made) -> None:
    """``git status`` and ``git diff`` in the task's worktree, whose
    repository is in the denied home and is read only; a commit is not
    written."""
    (made.mine.workspace / "README.md").write_text("# Small, changed\n", encoding="utf-8")
    ran = await made.sandbox().run("git status --porcelain && git diff --stat && git log -1 --format=%s", made.mine, LIMIT)
    assert ran.status == 0, ran
    assert ran.output.splitlines() == [" M README.md", " README.md | 2 +-", " 1 file changed, 1 insertion(+), 1 deletion(-)", "The small project"], ran
    before = Git(made.repository).head("kindling/T-1")
    ran = await made.sandbox().run("git -c user.name=t -c user.email=t@example.invalid commit -qam changed > /dev/null 2>&1 && echo COMMITTED || echo DENIED", made.mine, LIMIT)
    assert ran.output == "DENIED\n", ran
    assert Git(made.repository).head("kindling/T-1") == before


async def test_the_network_is_refused(made: Made) -> None:
    """A connection to a listener that the test opened on 127.0.0.1: made
    without the sandbox, refused within it, and the listener took none."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(False)
        port = listener.getsockname()[1]
        probe = f"nc -z -w 2 127.0.0.1 {port} > /dev/null 2>&1 && echo CONNECTED || echo REFUSED"
        unconfined = await asyncio.create_subprocess_shell(probe, stdout=asyncio.subprocess.PIPE)
        assert (await unconfined.communicate())[0] == b"CONNECTED\n"
        listener.accept()[0].close()
        ran = await made.sandbox().run(probe, made.mine, LIMIT)
        assert ran.output == "REFUSED\n", ran
        with pytest.raises(BlockingIOError):
            listener.accept()


async def test_a_command_cannot_signal_a_process_outside_its_sandbox(made: Made) -> None:
    """A process that the test started outside the sandbox: a confined
    ``kill`` of it is refused and it runs on.  A child of the command's own
    is ended by the command, as a program that manages its children needs."""
    target = await asyncio.create_subprocess_exec("/bin/sleep", "60")
    try:
        ran = await made.sandbox().run(f"kill -TERM {target.pid} > /dev/null 2>&1 && echo SIGNALLED || echo REFUSED", made.mine, LIMIT)
        assert ran.output == "REFUSED\n", ran
        await asyncio.sleep(0.3)
        assert target.returncode is None
        own = await made.sandbox().run("sleep 60 & child=$!; kill -TERM $child; wait $child; echo ended=$?", made.mine, LIMIT)
        assert own.output.endswith("ended=143\n"), own
    finally:
        if target.returncode is None:
            target.kill()
        await target.wait()


async def test_the_environment_is_the_command_s_own(made: Made) -> None:
    os.environ["KINDLING_TEST_SECRET"] = "not for the command"
    try:
        ran = await made.sandbox().run("env", made.mine, LIMIT)
    finally:
        del os.environ["KINDLING_TEST_SECRET"]
    given = dict(line.split("=", 1) for line in ran.output.splitlines())
    assert set(given) - {"PWD", "SHLVL", "_", "OLDPWD"} == {"PATH", "HOME", "TMPDIR", "LANG", "LC_ALL"}, ran
    assert (given["HOME"], given["TMPDIR"]) == (str(made.mine.scratch / "home"), str(made.mine.scratch / "tmp"))


def gone(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


async def all_gone(*pids: int) -> bool:
    """Whether each process has ended, within two seconds: one that the
    command left is reaped by the system, not by the test."""
    for _ in range(20):
        if all(gone(pid) for pid in pids):
            return True
        await asyncio.sleep(0.1)
    return False


async def test_a_command_at_its_limit_is_ended_with_all_that_it_started(made: Made) -> None:
    """At the time limit the command and what it put in the background are
    ended; a command that ends by itself and left a process in the
    background has it ended too; input is empty."""
    ran = await made.sandbox().run("sleep 300 & echo $! > waited.pid; sleep 300", made.mine, 1.0)
    assert ran.ended and ran.status is None, ran
    assert ran.said().startswith("ended: the command did not finish within 1 seconds")
    assert await all_gone(int((made.mine.workspace / "waited.pid").read_text()))

    ran = await made.sandbox().run("sleep 300 & echo $! > left.pid; echo done", made.mine, LIMIT)
    assert (ran.status, ran.output) == (0, "done\n"), ran
    assert await all_gone(int((made.mine.workspace / "left.pid").read_text()))

    ran = await made.sandbox().run("cat; echo read", made.mine, LIMIT)
    assert (ran.status, ran.output) == (0, "read\n"), ran


async def test_the_output_is_capped_at_its_end(made: Made) -> None:
    ran = await made.sandbox().run("i=0; while [ $i -lt 3000 ]; do echo line $i; i=$((i+1)); done", made.mine, LIMIT)
    assert len(ran.output.encode()) == 16_000 and ran.cut > 0, ran.cut
    assert ran.output.endswith("line 2999\n")
    assert f"the first {ran.cut} bytes of the output are not shown" in ran.said()


class Missing(Sandbox):
    """A machine on which the mechanism is not there."""

    def available(self) -> bool:
        return False


async def test_with_no_mechanism_nothing_runs(made: Made) -> None:
    sandbox = Missing(home=made.home, denied=[made.data])
    with pytest.raises(NoSandbox):
        await sandbox.run("echo ran > ran.txt", made.mine, LIMIT)
    assert not (made.mine.workspace / "ran.txt").exists()


def test_the_profile_for_one_place() -> None:
    """The profile as it is built, for a place under a data directory
    ``/D`` and a repository under a home ``/H``: the rules in their order,
    a later one winning over an earlier one."""
    sandbox = Sandbox(home=Path("/H"), denied=[Path("/D")], readable=[Path("/H/toolchain")])
    place = Place(workspace=Path("/D/workspaces/trees/T-1"), scratch=Path("/D/workspaces/scratch/T-1"), repository=Path("/H/repository"))
    assert sandbox.profile(place).splitlines() == [
        "(version 1)",
        "(allow default)",
        "(deny file-write*)",
        '(allow file-write* (subpath "/D/workspaces/trees/T-1") (subpath "/D/workspaces/scratch/T-1"))',
        '(deny file-write* (subpath "/D/workspaces/trees/T-1/.git"))',
        '(allow file-write-data (literal "/dev/null") (literal "/dev/zero") (literal "/dev/stdout") (literal "/dev/stderr"))',
        "(deny network*)",
        "(deny signal (target others))",
        '(deny file-read* (subpath "/H") (subpath "/D"))',
        '(allow file-read* (subpath "/D/workspaces/trees/T-1") (subpath "/D/workspaces/scratch/T-1") (subpath "/H/repository") (subpath "/H/toolchain"))',
        '(allow file-read-metadata (literal "/D") (literal "/D/workspaces") (literal "/D/workspaces/scratch") (literal "/D/workspaces/trees") (literal "/H"))',
    ]
