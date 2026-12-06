"""The parts of the deployment, for its operator: Kindling's own plugin.

    - id: parts
      name: kindling.parts:Parts

It reads the state of each plugin beside it, through the group that it is
in (``ctx.home``), and hears the kernel's events about them:
``PluginChanged``, ``PluginRemoved`` and ``PluginFailed``.  It adds two
routes to the app, each for a role that holds ``kindling.parts:read``,
which ``setup.sh`` grants to the operator:

    GET /parts                  each part: its id, its class, its state; a failed part's error
    GET /parts/events?from=     each change, as a server-sent event, from a number on

A change is numbered from 0 when the plugin is mounted, and kept in the
process: a stream that comes back with ``Last-Event-ID`` goes on after it.
The plugin needs the app and the gate and nothing of the runtime, so it is
not mounted again when the runtime is.
"""

# No ``from __future__ import annotations``: FastAPI reads the annotations of a route as they are.

import asyncio
from collections.abc import AsyncIterable, AsyncIterator, Iterator
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, Query
from fastapi.sse import EventSourceResponse, ServerSentEvent
from firebox import Context, Group, Plugin, PluginChanged, PluginConfig, PluginFailed, PluginRemoved, Status
from pydantic import BaseModel

from tinderbox.gate import Gate
from tinderbox.rest import AppClosing, RestApp
from tinderbox.rest.deps import Caller

OWNER = "kindling"
NOUN = f"{OWNER}.parts"
"""The noun of the scope that the routes take: ``kindling.parts:read``."""


class PartError(BaseModel):
    """What a failed part failed with: the class of the error and what it
    says, and no traceback."""

    error: str
    why: str


class Part(BaseModel):
    """One plugin of the deployment."""

    id: str
    """The id of its entry in the deployment file."""
    kind: str
    """Its class."""
    state: str
    """``inactive``, ``loading``, ``active``, ``unloading`` or ``failed``."""
    waits: list[str]
    """The services that an inactive part waits for."""
    error: PartError | None
    """What a failed part failed with."""


class PartsAnswer(BaseModel):
    """The parts, and the number of the next change: a stream from there
    misses nothing that came after this answer."""

    at: int
    parts: list[Part]


class Change(BaseModel):
    """One change of one part, as the kernel told it."""

    number: int
    """Its place among the changes since the plugin was mounted.  It is
    the ``id`` of its event too."""
    event: Literal["changed", "removed", "failed"]
    """``changed``: the part has a new state.  ``removed``: it was taken
    out of the deployment.  ``failed``: the kernel asks who takes
    responsibility for it, and ``task`` says whether one of its tasks
    ended with an error or its mount raised."""
    id: str
    state: str | None = None
    error: PartError | None = None
    task: bool | None = None


class Changes:
    """The changes since the plugin was mounted, and whoever waits for the
    next.  One wake-up for every reader, as a set ``asyncio.Event`` that is
    replaced at each change."""

    def __init__(self) -> None:
        self.kept: list[Change] = []
        self.closed = False
        self._wake = asyncio.Event()

    @property
    def next(self) -> int:
        return len(self.kept)

    def add(self, event: Literal["changed", "removed", "failed"], id: str, state: str | None = None, error: BaseException | None = None, task: bool | None = None) -> None:
        self.kept.append(Change(number=self.next, event=event, id=id, state=state, error=error_of(error), task=task))
        self._woken()

    def close(self) -> None:
        """End every stream: the app is closing, or the plugin is unmounted."""
        self.closed = True
        self._woken()

    def _woken(self) -> None:
        self._wake.set()
        self._wake = asyncio.Event()

    def start(self, given: str) -> int:
        """Where a stream starts: a number of a change, ``earliest``, or
        ``latest``, which is the next change.  A number that is not there
        yet is a ``ValueError``."""
        if given == "earliest":
            return 0
        if given == "latest":
            return self.next
        if not given.isdigit() or int(given) > self.next:
            raise ValueError(f"'{given}' is no change to start at: a number up to {self.next}, 'earliest' or 'latest'")
        return int(given)

    async def follow(self, start: int) -> AsyncIterator[Change]:
        """Each change from *start* on: what is kept, then each as it comes,
        until the changes are closed."""
        at = start
        while not self.closed:
            wake = self._wake
            while at < self.next:
                yield self.kept[at]
                at += 1
            await wake.wait()


def error_of(error: BaseException | None) -> PartError | None:
    return None if error is None else PartError(error=type(error).__name__, why=str(error))


class Parts(Plugin[PluginConfig]):
    """Lists the parts of its group with their states, and streams their
    changes, to a role that holds ``kindling.parts:read``.

    One step for each thing that a subclass might change: ``parts``, what
    the list has; ``router``, the routes."""

    needs = (RestApp, Gate)

    async def mount(self, ctx: Context) -> None:
        home = ctx.home
        gate = ctx.get(Gate)
        changes = Changes()
        # The gate checks a grant on another noun of Kindling's over HTTP (docs/gate.md, GATE-8).
        await ctx.enter(gate.own(OWNER, ["parts"]))
        ctx.on(PluginChanged, lambda changed: self.heard_change(home, changes, changed))
        ctx.on(PluginRemoved, lambda removed: self.heard_removal(home, changes, removed))
        # An asked event stops at the first answer, and the supervisor answers: this listener asks first and answers nothing.
        ctx.on(PluginFailed, lambda failed: self.heard_failure(home, changes, failed), prepend=True)
        ctx.on(AppClosing, lambda closing: changes.close())
        ctx.defer(changes.close)
        await ctx.enter(ctx.get(RestApp).include(self.router(home, gate, changes)))

    def heard_change(self, home: Group, changes: Changes, changed: PluginChanged) -> None:
        if changed.group is home:
            changes.add("changed", changed.id, state=str(changed.state), error=changed.error)

    def heard_removal(self, home: Group, changes: Changes, removed: PluginRemoved) -> None:
        if removed.group is home:
            changes.add("removed", removed.id)

    def heard_failure(self, home: Group, changes: Changes, failed: PluginFailed) -> None:
        if failed.group is home:
            changes.add("failed", failed.id, state="failed", error=failed.error, task=failed.task)

    def parts(self, home: Group) -> Iterator[Part]:
        """Each plugin of the group, in the order of its entries."""
        for id, status in home.states().items():
            yield self.part(id, type(home.plugins[id]).__name__, status)  # friction 021

    def part(self, id: str, kind: str, status: Status) -> Part:
        return Part(id=id, kind=kind, state=str(status.state), waits=[service.__name__ for service in status.waits], error=error_of(status.error))  # friction 021

    def router(self, home: Group, gate: Gate, changes: Changes) -> APIRouter:
        router = APIRouter(tags=["parts"])

        async def allowed(caller: Caller) -> None:
            """The caller's role holds ``kindling.parts:read``; otherwise
            the gate's ``PermissionDeniedError``, which is 403."""
            (await gate.effective_scopes_for(caller.roles)).require("read", NOUN)

        allowed_only = [Depends(allowed)]

        def start(
            given: Annotated[str, Query(alias="from", description="Where to start: the number of a change, `earliest`, or `latest` for only what comes.")] = "latest",
            last: Annotated[str | None, Header(alias="Last-Event-ID", description="The `id` of the last event that the reader had. The stream goes on after it.")] = None,
        ) -> int:
            return changes.start(str(int(last) + 1) if last is not None and last.isdigit() else given)

        @router.get("/parts", dependencies=allowed_only)
        async def listed() -> PartsAnswer:
            """Each part of the deployment: its id, its class and its state,
            with what an inactive part waits for and what a failed part
            failed with; and the number of the next change."""
            return PartsAnswer(at=changes.next, parts=list(self.parts(home)))

        @router.get("/parts/events", response_class=EventSourceResponse, dependencies=allowed_only)
        async def events(offset: Annotated[int, Depends(start)]) -> AsyncIterable[ServerSentEvent]:
            """Each change of a part from a number on, as it comes, until
            the deployment stops."""
            async for change in changes.follow(offset):
                yield ServerSentEvent(id=str(change.number), data=change)

        return router
