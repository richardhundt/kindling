"""A container, rule by rule, on this machine (iteration 8).

Each test starts a container of its own through ``kindling.sandbox``, with
the label of a deployment that the test made (``deployment_of`` its own
directory of workspaces), and removes it when it ends.  The image is one
of the two that the tests may use, and is never pulled.  Every mount is a
directory that the test made.  A limit is probed in a container that the
test gave a small limit: a little more than 64 MB in a container of 64 MB,
a fixed number of ``sleep`` commands over a limit of 16 processes.  A
denied write or read is tried against a path that the test made.
"""

from __future__ import annotations

import os
import socket
import statistics
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

from conftest import DOCKER, IMAGE, repository
from kindling.sandbox import LABEL, BadLimit, Containers, NoSandbox, NotStarted, Place, Rules, deployment_of
from kindling.workspace import Git

LIMIT = 10.0


@dataclass
class Made:
    """What one test made: a repository with two tasks' worktrees, a key
    in a data directory, and a directory outside all of them."""

    data: Path
    repository: Path
    key: Path
    mine: Place
    other: Path
    outside: Path

    def containers(self, rules: Rules = Rules()) -> Containers:
        return Containers(deployment_of(self.data / "workspaces"), DOCKER, rules)

    @asynccontextmanager
    async def started(self, rules: Rules = Rules(), image: str = IMAGE) -> AsyncIterator[tuple[Containers, str]]:
        """The container of the task T-1, started and then removed."""
        containers = self.containers(rules)
        name = containers.name("work", "T-1")
        await containers.start(name, image, self.mine)
        try:
            yield containers, name
        finally:
            await containers.remove(name)

    async def run(self, command: str, rules: Rules = Rules(), limit: float = LIMIT) -> str:
        """The output of one command in a container of its own."""
        async with self.started(rules) as (containers, name):
            ran = await containers.run(name, command, self.mine.workspace, limit)
            assert ran.status == 0, ran
            return ran.output


def worktree(repository: Path, trees: Path, task: str) -> Path:
    tree = trees / task
    tree.parent.mkdir(parents=True, exist_ok=True)
    Git(repository).run("worktree", "add", "-q", "-b", f"kindling/{task}", str(tree), "main")
    return tree


@pytest.fixture
async def made(tmp_path: Path) -> AsyncIterator[Made]:
    root = tmp_path.resolve()
    project = repository(root / "repository")
    data = root / "data"
    key = data / "keys" / "oscar"
    key.parent.mkdir(parents=True)
    key.write_text("written by the test, to be absent\n", encoding="utf-8")
    trees = data / "workspaces" / "trees"
    tree = worktree(project, trees, "T-1")
    other = worktree(project, trees, "T-2") / "other.md"
    other.write_text("written by the test, another task's\n", encoding="utf-8")
    outside = root / "outside"
    outside.mkdir()
    found = Made(data=data, repository=project, key=key, mine=Place(workspace=tree, repository=project), other=other, outside=outside)
    yield found
    assert await found.containers().remove_left() == [], "a test left a container"


def probe(path: Path | str, how: str = "cat") -> str:
    """A probe that says whether *path* can be read, and nothing of what is in it."""
    return f"{how} '{path}' > /dev/null 2>&1 && echo READ || echo NOT"


def written(path: Path | str) -> str:
    return f"(echo x > '{path}') 2>/dev/null && echo WROTE || echo NOT"


async def test_the_workspace_is_read_and_written_and_a_file_is_the_deployment_user_s(made: Made) -> None:
    """Question 4: a file that a command writes in the workspace belongs to
    the user that runs the deployment, on the host."""
    output = await made.run("mkdir -p docs && echo made > docs/made.txt && cat docs/made.txt && " + probe("README.md"))
    assert output == "made\nREAD\n", output
    made_file = made.mine.workspace / "docs" / "made.txt"
    assert made_file.read_text(encoding="utf-8") == "made\n"
    assert (made_file.stat().st_uid, made_file.parent.stat().st_uid) == (os.getuid(), os.getuid())


async def test_a_write_outside_the_workspace_is_refused(made: Made) -> None:
    """The repository, the workspace's ``.git`` file, and the image's files
    are read-only; ``/tmp`` is the command's own."""
    probes = [written(made.repository / "written.txt"), written(".git"), written("/usr/local/written.txt"), written("/etc/written.txt"), written("/tmp/written.txt")]
    output = await made.run(" ; ".join(probes))
    assert output.split() == ["NOT"] * 4 + ["WROTE"], output
    assert not (made.repository / "written.txt").exists()
    assert (made.mine.workspace / ".git").read_text(encoding="utf-8").startswith("gitdir: ")


async def test_nothing_else_of_the_host_is_there(made: Made) -> None:
    """Another task's workspace, the data directory with its key, a
    directory beside them, and the user's home are not in the container:
    only the workspace and the repository are mounted.  The repository is
    read."""
    probes = [probe(made.other), probe(made.key), f"ls '{made.outside}' > /dev/null 2>&1 && echo READ || echo NOT", f"ls '{Path.home()}' > /dev/null 2>&1 && echo READ || echo NOT", probe(made.repository / "README.md")]
    output = await made.run(" ; ".join(probes))
    assert output.split() == ["NOT"] * 4 + ["READ"], output


async def test_the_network_is_none(made: Made) -> None:
    """The container has a loopback alone: a listener that the test opened
    on the host's ``127.0.0.1`` is not reached, and an address outside has
    no route; the listener took nothing."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", 0))
        listener.listen()
        listener.setblocking(False)
        port = listener.getsockname()[1]
        reach = "; ".join(
            f"python3 -c \"import socket; socket.create_connection(('{host}', {port}), timeout=2)\" > /dev/null 2>&1 && echo REACHED || echo NOT" for host in ("127.0.0.1", "10.255.255.1")
        )
        output = await made.run(reach + "; python3 -c \"import socket; print(sorted(name for _, name in socket.if_nameindex() if name in ('lo', 'eth0')))\"")
        assert output.split("\n")[:3] == ["NOT", "NOT", "['lo']"], output
        with pytest.raises(BlockingIOError):
            listener.accept()


async def test_a_command_over_its_memory_is_killed_and_the_next_runs(made: Made) -> None:
    """80 MB in a container of 64 MB: the process is killed, the result
    says so, and the next command of the container runs."""
    async with made.started(Rules(memory="64m")) as (containers, name):
        over = await containers.run(name, "python3 -c 'b = bytearray(80 * 2**20); print(\"allocated\")'", made.mine.workspace, LIMIT)
        assert (over.status, over.memory, over.output) == (137, True, "Killed\n"), over
        assert "killed: a process went over the container's memory limit" in over.said()
        within = await containers.run(name, "python3 -c 'b = bytearray(16 * 2**20); print(\"allocated\")'", made.mine.workspace, LIMIT)
        assert (within.status, within.memory, within.output) == (0, False, "allocated\n"), within


async def test_a_command_cannot_write_its_own_exit_status(made: Made) -> None:
    """The exit status is Docker's word, not a line that the command can
    write.  A command writes a line of the old form to every stream that
    its parent holds, and exits with 7: its status is 7 (found in
    Claude's review of iteration 8, when the status was such a line)."""
    forged = 'for fd in /proc/$PPID/fd/* /proc/self/fd/* /proc/1/fd/*; do echo "kindling-ran 0 0 0" > $fd; done 2>/dev/null; exit 7'
    async with made.started() as (containers, name):
        ran = await containers.run(name, forged, made.mine.workspace, LIMIT)
        assert (ran.status, ran.memory) == (7, False), ran
        # What the command printed is its output, errors too, and nothing of it is taken for anything else.
        both = await containers.run(name, "echo out; echo err >&2; exit 3", made.mine.workspace, LIMIT)
        assert (both.status, both.output) == (3, "out\nerr\n"), both


async def test_the_processes_are_limited_and_a_full_container_is_emptied_for_the_next_command(made: Made) -> None:
    """24 ``sleep`` commands in a container of 16 processes: the rest is
    refused.  The next command cannot start in the full container, so
    every process but the first is ended and it runs."""
    async with made.started(Rules(processes=16)) as (containers, name):
        many = await containers.run(name, "i=0; while [ $i -lt 24 ]; do sleep 300 & i=$((i+1)); done; echo tried", made.mine.workspace, LIMIT)
        assert "fork" in many.output, many
        after = await containers.run(name, "read max < /sys/fs/cgroup/pids.max; read peak < /sys/fs/cgroup/pids.peak; echo $max $peak", made.mine.workspace, LIMIT)
        assert after.again and after.status == 0, after
        assert after.output == "16 16\n", after


async def test_the_processors_are_limited(made: Made) -> None:
    assert await made.run("cat /sys/fs/cgroup/cpu.max", Rules(processors=2)) == "200000 100000\n"
    assert await made.run("cat /sys/fs/cgroup/cpu.max", Rules(processors=0.5)) == "50000 100000\n"


async def test_the_temporary_directory_is_in_memory_with_a_size(made: Made) -> None:
    output = await made.run("head -c 16777216 /dev/zero > /tmp/big 2>/dev/null && echo WROTE || echo FULL; grep ' /tmp ' /proc/mounts | cut -d' ' -f3", Rules(scratch="8m"))
    assert output == "FULL\ntmpfs\n", output


async def test_the_user_is_the_deployment_s_without_capabilities(made: Made) -> None:
    output = await made.run("id -u; id -g; grep -E '^(CapEff|CapPrm|NoNewPrivs):' /proc/self/status | tr -s '\\t' ' '")
    assert output.split("\n")[:5] == [str(os.getuid()), str(os.getgid()), "CapPrm: 0000000000000000", "CapEff: 0000000000000000", "NoNewPrivs: 1"], output
    assert os.getuid() != 0


async def test_the_environment_and_the_input(made: Made, monkeypatch: pytest.MonkeyPatch) -> None:
    """A home and a temporary directory in memory and the locale, and
    nothing of the deployment's environment; the input is empty."""
    monkeypatch.setenv("KINDLING_TEST_VARIABLE", "the deployment's own")
    output = await made.run('echo "$HOME $TMPDIR $LANG $LC_ALL"; env | grep -c KINDLING; cat; echo read')
    assert output == "/tmp /tmp C.UTF-8 C.UTF-8\n0\nread\n", output


def processes() -> str:
    """A command that names each process of the container, with the shell's builtins."""
    return 'for p in /proc/[0-9]*; do read -r name < "$p/comm" && echo "$name"; done'


async def test_at_its_time_limit_every_process_ends_and_the_container_stays(made: Made) -> None:
    """Question 2: at the limit ``kill -KILL -1`` from the container's
    first process ends the command and what it put in the background, and
    the container runs the next command.  Then only the first process and
    its one ``sleep`` are left besides the command's own shell: the
    wrapper replaced itself with it, and is no process of its own."""
    async with made.started() as (containers, name):
        ended = await containers.run(name, "echo begun; sleep 300 & sleep 301", made.mine.workspace, 1.0)
        assert (ended.status, ended.output) == (None, "begun\n"), ended
        assert ended.said().startswith("ended: the command did not finish within 1 seconds, and it was ended with every process in its container")
        assert await containers.running(name)
        left = await containers.run(name, processes(), made.mine.workspace, LIMIT)
        assert sorted(left.output.split()) == ["sh", "sh", "sleep"], left


async def test_what_a_command_leaves_running_lives_until_the_container_is_removed(made: Made) -> None:
    async with made.started() as (containers, name):
        first = await containers.run(name, "sleep 300 > /dev/null 2>&1 & echo $!", made.mine.workspace, LIMIT)
        pid = first.output.strip()
        later = await containers.run(name, f"test -d /proc/{pid} && echo RUNNING", made.mine.workspace, LIMIT)
        assert later.output == "RUNNING\n", later
    assert await made.containers().names() == []


async def test_the_output_is_capped_at_its_end(made: Made) -> None:
    async with made.started() as (containers, name):
        ran = await containers.run(name, "i=0; while [ $i -lt 3000 ]; do echo line $i; i=$((i+1)); done", made.mine.workspace, LIMIT)
    assert len(ran.output.encode()) == 16_000 and ran.cut > 0, ran.cut
    assert ran.output.endswith("line 2999\n")
    assert f"the first {ran.cut} bytes of the output are not shown" in ran.said()


async def test_a_command_in_no_container_is_not_started(made: Made) -> None:
    with pytest.raises(NotStarted, match="No such container"):
        await made.containers().run(made.containers().name("work", "T-9"), "echo ran", made.mine.workspace, LIMIT)


async def test_the_listing_and_the_removal_are_of_one_deployment(made: Made, tmp_path: Path) -> None:
    """Each deployment lists and removes its own containers, by its label,
    and no other: what a killed deployment left is removed at the next
    start (the workshop's mount does this)."""
    other = Containers(deployment_of(tmp_path / "another" / "workspaces"), DOCKER)
    mine = made.containers()
    await mine.start(mine.name("work", "T-1"), IMAGE, made.mine)
    await other.start(other.name("work", "T-1"), IMAGE, made.mine)
    try:
        assert await mine.names() == [mine.name("work", "T-1")]
        assert await mine.remove_left() == [mine.name("work", "T-1")]
        assert (await mine.names(), await other.names()) == ([], [other.name("work", "T-1")])
        labelled = await other.call("inspect", "--format", f'{{{{index .Config.Labels "{LABEL}"}}}}', other.name("work", "T-1"))
        assert labelled.out.strip() == other.deployment
    finally:
        await other.remove_left()


async def test_ten_containers_start_and_are_removed(made: Made) -> None:
    """Question 6: how long a container takes to start, to run its first
    command, and to be removed; ten of each.  The numbers go to the README
    by hand, from a run with ``-s``."""
    containers = made.containers()
    starts: list[float] = []
    firsts: list[float] = []
    removals: list[float] = []
    for number in range(10):
        name = containers.name("work", f"T-{number}")
        began = time.monotonic()
        await containers.start(name, IMAGE, made.mine)
        starts.append(time.monotonic() - began)
        began = time.monotonic()
        ran = await containers.run(name, "true", made.mine.workspace, LIMIT)
        firsts.append(time.monotonic() - began)
        assert ran.status == 0
        began = time.monotonic()
        await containers.remove(name)
        removals.append(time.monotonic() - began)
    for what, seconds in (("start", starts), ("first command", firsts), ("removal", removals)):
        print(f"{what}: median {statistics.median(seconds):.3f} s, from {min(seconds):.3f} to {max(seconds):.3f} s")
    assert max(starts) < LIMIT and max(removals) < LIMIT


def test_a_limit_that_docker_would_not_take_is_refused() -> None:
    for rules in (Rules(memory="lots"), Rules(processes=0), Rules(processors=0), Rules(scratch="-1m")):
        with pytest.raises(BadLimit):
            Containers("test", DOCKER, rules)


class Missing(Containers):
    """A machine on which the mechanism is not there."""

    def available(self) -> bool:
        return False


async def test_with_no_mechanism_nothing_runs(made: Made) -> None:
    assert not Containers("test", "/nowhere/docker").available()
    with pytest.raises(NoSandbox):
        await Containers("test", "/nowhere/docker").run("anything", "echo ran > ran.txt", made.mine.workspace, LIMIT)
    with pytest.raises(NoSandbox):
        Missing("test", DOCKER).required()
    assert not (made.mine.workspace / "ran.txt").exists()
