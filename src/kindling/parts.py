"""Operator HTTP/SSE plugin exposing live Firebox plugin states.

    - id: parts
      name: kindling.parts:Parts

Reads sibling plugin states from ``ctx.home`` and subscribes to kernel lifecycle
events (``PluginChanged``, ``PluginRemoved``, ``PluginFailed``). Mounts two
routes guarded by ``kindling.parts:read`` (granted to ``operator`` by
``setup.sh``):

    GET /parts                  Snapshot of every plugin's ID, class, state, and error
    GET /parts/events?from=     SSE stream of plugin lifecycle changes from a sequence number

Change numbers start at 0 when the plugin mounts and live in memory; clients
reconnecting with ``Last-Event-ID`` resume after that event. Because this
plugin depends only on ``RestApp`` and ``Gate`` (not ``Runtime``), it stays
mounted when the runtime restarts.
"""

# Omit ``from __future__ import annotations`` so FastAPI evaluates route annotations at runtime.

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
"""Gate scope noun guarding the parts routes (``kindling.parts:read``)."""


class PartError(BaseModel):
    """Error class name and message from a failed plugin (no traceback)."""

    error: str
    why: str


class Part(BaseModel):
    """Status snapshot for a single plugin in the deployment."""

    id: str
    """Plugin ID from the deployment YAML."""
    kind: str
    """Plugin class name."""
    state: str
    """Lifecycle state: ``inactive``, ``loading``, ``active``, ``unloading``, or ``failed``."""
    waits: list[str]
    """Service class names that an inactive plugin is waiting for."""
    error: PartError | None
    """Failure details when ``state == 'failed'``."""


class PartsAnswer(BaseModel):
    """Current plugin snapshot plus the next change sequence number for
    gap-free SSE resumption."""

    at: int
    parts: list[Part]


class Change(BaseModel):
    """Single plugin lifecycle event emitted by the Firebox kernel."""

    number: int
    """Zero-based sequence number since mount (also sent as the SSE ``id``)."""
    event: Literal["changed", "removed", "failed"]
    """Event kind: ``changed`` (new state), ``removed`` (dropped from group), or
    ``failed`` (task failure or mount exception, indicated by ``task``)."""
    id: str
    state: str | None = None
    error: PartError | None = None
    task: bool | None = None


class Changes:
    """In-memory log of plugin lifecycle changes with fan-out notification.

    Each appended change sets and replaces an ``asyncio.Event`` so all active
    SSE followers wake immediately.
    """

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
        """Close the change log and wake all active SSE streams."""
        self.closed = True
        self._woken()

    def _woken(self) -> None:
        self._wake.set()
        self._wake = asyncio.Event()

    def start(self, given: str) -> int:
        """Parse a stream start cursor: a non-negative sequence number,
        ``earliest`` (0), or ``latest`` (next sequence number).

        Raises:
            ValueError: If *given* is malformed or beyond the current sequence number.
        """
        if given == "earliest":
            return 0
        if given == "latest":
            return self.next
        if not given.isdigit() or int(given) > self.next:
            raise ValueError(f"'{given}' is no change to start at: a number up to {self.next}, 'earliest' or 'latest'")
        return int(given)

    async def follow(self, start: int) -> AsyncIterator[Change]:
        """Yield stored changes from *start* onward and then stream new changes
        until ``close()`` is called."""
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
    """Exposes sibling plugin states and lifecycle change streams over HTTP to
    callers holding ``kindling.parts:read``.

    Subclasses can override ``parts`` to customize snapshot generation or
    ``router`` to extend the HTTP routes.
    """

    needs = (RestApp, Gate)

    async def mount(self, ctx: Context) -> None:
        home = ctx.home
        gate = ctx.get(Gate)
        changes = Changes()
        # Register the custom kindling.parts noun with the gate (docs/gate.md, GATE-8).
        await ctx.enter(gate.own(OWNER, ["parts"]))
        ctx.on(PluginChanged, lambda changed: self.heard_change(home, changes, changed))
        ctx.on(PluginRemoved, lambda removed: self.heard_removal(home, changes, removed))
        # Prepend so we observe PluginFailed before the supervisor handles and consumes it.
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
        """Yield a ``Part`` snapshot for each plugin in *home*, in declaration order."""
        for id, status in home.states().items():
            yield self.part(id, type(home.plugins[id]).__name__, status)  # friction 021

    def part(self, id: str, kind: str, status: Status) -> Part:
        return Part(id=id, kind=kind, state=str(status.state), waits=[service.__name__ for service in status.waits], error=error_of(status.error))  # friction 021

    def router(self, home: Group, gate: Gate, changes: Changes) -> APIRouter:
        router = APIRouter(tags=["parts"])

        async def allowed(caller: Caller) -> None:
            """Require ``kindling.parts:read`` or raise ``PermissionDeniedError`` (HTTP 403)."""
            (await gate.effective_scopes_for(caller.roles)).require("read", NOUN)

        allowed_only = [Depends(allowed)]

        def start(
            given: Annotated[str, Query(alias="from", description="Starting sequence number, `earliest`, or `latest` for new changes only.")] = "latest",
            last: Annotated[str | None, Header(alias="Last-Event-ID", description="Last SSE event ID received by the client; resumes from the next change.")] = None,
        ) -> int:
            return changes.start(str(int(last) + 1) if last is not None and last.isdigit() else given)

        @router.get("/parts", dependencies=allowed_only)
        async def listed() -> PartsAnswer:
            """Return every plugin's ID, class, state, unmet dependencies, and
            failure details, together with the next change sequence number."""
            return PartsAnswer(at=changes.next, parts=list(self.parts(home)))

        @router.get("/parts/events", response_class=EventSourceResponse, dependencies=allowed_only)
        async def events(offset: Annotated[int, Depends(start)]) -> AsyncIterable[ServerSentEvent]:
            """Stream plugin lifecycle changes from *offset* onward until shutdown."""
            async for change in changes.follow(offset):
                yield ServerSentEvent(id=str(change.number), data=change)

        return router
