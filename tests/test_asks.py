"""Each ask that runs commands has a container of its own, and the workshop
limits how many exist at once (iteration 8).

The deployments here have the shell's script at the worker
(``scripted.ShellWorker``), the image of ``conftest.IMAGE``, and the tests'
plugin ``opened:Opened``, which gives ``Runtime.active_dispatches()`` a route.  A
watcher samples the open asks and the deployment's containers while a test
runs.  Every command is one that a test wrote in a task's brief.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from pathlib import Path

from conftest import APP, IMAGE, Deployment, deployed, scripted, shell, until
from kindling.sandbox import Containers, Place
from kindling.workspace import parse_pass_id
from people import Json, Person, signed_in
from test_workshop import SMALL, sealed, trees

OPENED = '- {id: opened, name: "opened:Opened"}\n'


@asynccontextmanager
async def with_workers(tmp_path: Path, **settings: str) -> AsyncIterator[Deployment]:
    """The deployment of ``agent.yml`` with the shell's script at the
    worker, the route of the open asks, and the workshop's *settings*."""
    patch = tmp_path / "scripted.yml"
    patch.write_text(scripted("ShellWorker") + shell() + OPENED, encoding="utf-8")
    async with deployed(tmp_path / "data", APP / "agent.yml", patch, settings=settings) as made:
        made.makeup(SMALL, "small", "Small")
        yield made


@dataclass
class Sample:
    asks: list[Json]
    """The open asks of the worker: each with its task and whether its actor has begun."""
    containers: list[str]


@dataclass
class Watched:
    samples: list[Sample] = field(default_factory=list[Sample])

    def most(self) -> int:
        return max(len(sample.containers) for sample in self.samples)


@asynccontextmanager
async def watching(deployment: Deployment, person: Person) -> AsyncIterator[Watched]:
    """Sample the open asks of the worker and the containers, about twenty
    times a second, until the block is left."""
    watched = Watched()

    async def sample() -> None:
        while True:
            opened = (await person.client.get("/opened")).json()
            asks = [{"task": parse_pass_id(ask["keys"]["passId"])[0], "begun": ask["begun"]} for ask in opened if ask["role"] == "Work/worker"]
            watched.samples.append(Sample(asks, await deployment.containers.names()))
            await asyncio.sleep(0.05)

    task = asyncio.create_task(sample())
    try:
        yield watched
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


async def test_two_workers_work_at_once_each_in_its_own_container(tmp_path: Path) -> None:
    """Two tasks assigned: both workers are asked at once, each in its own
    container, and neither sees the other's workspace.  The containers
    have 64 MB: one worker's command that goes over it is killed, the model
    is told, its next command runs, and the other worker goes on."""
    async with with_workers(tmp_path, memory="64m") as deployment:
        root = trees(deployment)
        briefs = {
            "T-1": f"run sleep 1.5 && ls {root} && cat {root}/T-2/docs/board.md; run python3 -c 'b = bytearray(80 * 2**20)'; run echo after",
            "T-2": f"run sleep 1.5 && ls {root} && cat {root}/T-1/docs/board.md",
        }
        async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
            async with watching(deployment, olga) as watched:
                for task, brief in briefs.items():
                    await olga.plan("small", task, f"Task {task}", brief, about="small:board")
                    assert (await olga.assign(task)).status_code == 201
                takes = {task: await sealed(rita, task) for task in briefs}
            both = [sample for sample in watched.samples if sorted((ask["task"], ask["begun"]) for ask in sample.asks) == [("T-1", True), ("T-2", True)]]
            names = sorted(deployment.containers.name("work", task) for task in briefs)
            assert any(sample.containers == names for sample in both), "the two workers were never at work at once, each with its container"
            said = {task: take["in"]["patch"].split("; ") for task, take in takes.items()}
            # Each saw its own workspace among the trees, and not the other's.
            assert said["T-1"][2].startswith("exit status 1\nT-1\ncat: "), said["T-1"]
            assert said["T-2"][2].startswith("exit status 1\nT-2\ncat: "), said["T-2"]
            assert said["T-1"][3] == "exit status 137\nkilled: a process went over the container's memory limit, and the system killed it\nKilled\n", said["T-1"]
            assert said["T-1"][4] == "exit status 0\nafter\n", said["T-1"]
            assert await deployment.containers.names() == []


async def test_with_one_container_the_second_ask_waits_and_begins_after_the_first(tmp_path: Path) -> None:
    """``containers: 1``: of two workers, one is asked and the other waits
    with ``begun: false``; it begins when the first ask has ended, and at
    no moment are there two containers."""
    async with with_workers(tmp_path, containers="1") as deployment:
        async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita:
            async with watching(deployment, olga) as watched:
                for task in ("T-1", "T-2"):
                    await olga.plan("small", task, f"Task {task}", "run sleep 1.5 && echo slept", about="small:board")
                    assert (await olga.assign(task)).status_code == 201
                for task in ("T-1", "T-2"):
                    await sealed(rita, task)
            assert watched.most() == 1
            # One at work and the other waiting; before that, both waiting while the first's container starts.
            assert any(sorted(ask["begun"] for ask in sample.asks) == [False, True] for sample in watched.samples)
            # The one that waited began only when the first had ended: never two begun at once.
            assert all(sum(ask["begun"] for ask in sample.asks) <= 1 for sample in watched.samples)
            assert await deployment.containers.names() == []


async def ids(containers: Containers) -> set[str]:
    called = await containers.call("ps", "--all", "--quiet", "--no-trunc", "--filter", f"label=kindling.deployment={containers.deployment}")
    return set(called.out.split())


async def test_a_stop_leaves_no_container_and_a_start_removes_what_a_kill_left(tmp_path: Path) -> None:
    """Question 5.  With one container, a stop while one ask works past
    the kernel's grace and the other waits for the slot: both asks are
    cancelled, and no container is left.  Started again, the owed turns are
    asked; killed then, its container is left; started once more, the
    workshop removes it before it asks anything."""
    slow = "run sleep 1.9; run sleep 1.9; run sleep 1.9"
    async with with_workers(tmp_path, containers="1") as deployment:
        async with signed_in(deployment, "olga", "Work/lead") as olga:
            async with watching(deployment, olga) as watched:
                for task in ("T-1", "T-2"):
                    await olga.plan("small", task, f"Task {task}", slow, about="small:board")
                    assert (await olga.assign(task)).status_code == 201

                async def one_waits() -> bool | None:
                    return True if any(sorted(ask["begun"] for ask in sample.asks) == [False, True] for sample in watched.samples) else None

                await until(one_waits, "one ask at work and one waiting")
        assert deployment.stop() == 0
        assert await deployment.containers.names() == []

        await deployment.start()
        async with signed_in(deployment, "olga", "Work/lead") as olga:

            async def at_work() -> set[str] | None:
                return (await ids(deployment.containers)) or None

            left = await until(at_work, "a container of an owed turn")
        deployment.kill()
        assert await ids(deployment.containers) == left

        await deployment.start()
        assert not (left & await ids(deployment.containers)), "the container that the killed deployment left is still there"


async def test_a_container_that_is_not_started_is_asked_again_and_then_parked(tmp_path: Path) -> None:
    """Question 3.  A container of another label holds the name of the
    worker's container, so Docker does not start it: the listener fails
    the ask with ``ContainerNotStarted``, which Kindling's runtime names as
    transient.  The turn is asked again, then parked, and the operator
    sees why; with the name free again, his release has it done."""
    async with with_workers(tmp_path) as deployment:
        blocker = Containers("blocker-" + deployment.containers.deployment, deployment.containers.program)
        name = deployment.containers.name("work", "T-1")
        (tmp_path / "blocker" / "workspace").mkdir(parents=True)
        (tmp_path / "blocker" / "repository").mkdir()
        made = await blocker.call(*blocker.argv(name, IMAGE, Place(tmp_path / "blocker" / "workspace", tmp_path / "blocker" / "repository")))
        assert made.status == 0, made.err
        try:
            async with signed_in(deployment, "olga", "Work/lead") as olga, signed_in(deployment, "rita") as rita, signed_in(deployment, "oscar") as oscar:
                await olga.plan("small", "T-1", "Task T-1", "run echo ran", about="small:board")
                assert (await olga.assign("T-1")).status_code == 201

                async def parked() -> Json | None:
                    answer = await oscar.client.get("/parked")
                    assert answer.status_code == 200, answer.text
                    found: Json | None = next((turn for turn in answer.json() if turn["keys"] == {"passId": "T-1.p1"}), None)
                    return found

                turn = await until(parked, "the worker's parked turn")
                assert (turn["role"], turn["error"], turn["reason"], turn["attempts"]) == ("Work/worker", "ContainerNotStarted", "exhausted", 2), turn
                assert "is already in use" in turn["why"], turn
                # The listener removed nothing of another label's, also after the asks that failed.
                assert await blocker.names() == [name]
                await blocker.remove(name)
                release = {"role": "Work/worker", "keys": {"passId": "T-1.p1"}}
                assert (await oscar.client.post("/parked/release", json=release)).status_code == 204
                take = await sealed(rita, "T-1")
                assert take["in"]["patch"].split("; ")[2] == "exit status 0\nran\n", take
        finally:
            await blocker.remove_left()
        assert await deployment.containers.names() == []
