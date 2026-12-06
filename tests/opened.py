"""A plugin of the tests' own: the asks that are open, over HTTP.

    - {id: opened, name: "opened:Opened"}

``Runtime.active_dispatches()`` has no route (``docs/runtime.md``, "Choices that Claude
made"), and the tests run the deployment in a process of its own, so this
plugin gives it one, ``GET /opened``, for any role with a token.
"""

# No ``from __future__ import annotations``: FastAPI reads the annotations of a route as they are.

from typing import Any

from fastapi import APIRouter
from firebox import Context, Plugin, PluginConfig

from tinderbox.rest import RestApp
from tinderbox.rest.deps import Caller
from tinderbox.runtime import Runtime


class Opened(Plugin[PluginConfig]):
    needs = (Runtime, RestApp)

    async def mount(self, ctx: Context) -> None:
        runtime = ctx.get(Runtime)
        router = APIRouter(tags=["tests"])

        @router.get("/opened")
        async def opened(caller: Caller) -> list[dict[str, Any]]:
            return [dict(one) for one in runtime.active_dispatches()]

        await ctx.enter(ctx.get(RestApp).include(router))
