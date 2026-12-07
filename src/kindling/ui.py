"""Bundled Web UI static-asset plugin for Kindling.

    - id: ui
      name: kindling.ui:Ui
      config:
        directory: ui/dist      # built Vite bundle (index.html + assets/)

Serves the built Kindling Web Awesome console directly from the deployment's
HTTP server at ``/`` and ``/assets/*`` so operators can run Kindling without a
separate Vite process. Vite (``cd ui && pnpm exec vite``) remains available for
hot-reload frontend development against the same API.

Routes are registered with ``include_in_schema=False`` and restricted strictly
to ``GET /`` and ``GET /assets/{file_path:path}`` so they never shadow API
endpoints, ``/docs``, or ``/openapi.json``.
"""

# Omit ``from __future__ import annotations`` so FastAPI evaluates route annotations at runtime.

from pathlib import Path

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from firebox import Context, Plugin, PluginConfig

from tinderbox.rest import RestApp

_MISSING_BUNDLE_HTML = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <title>Kindling — UI bundle not built</title>
    <style>
      body { font-family: system-ui, sans-serif; background: #12151a; color: #e6edf3; padding: 3rem; line-height: 1.5; }
      code { background: #1c222b; padding: 0.2rem 0.45rem; border-radius: 4px; color: #ffb454; }
    </style>
  </head>
  <body>
    <h1>Kindling UI bundle not found</h1>
    <p>Build the frontend bundle to serve the console directly from this server:</p>
    <pre><code>cd ui &amp;&amp; pnpm install &amp;&amp; pnpm run build</code></pre>
    <p>Or run the Vite dev server on <code>http://localhost:5188</code> for live reload, or visit <a href="/docs" style="color:#ffb454">/docs</a> for the OpenAPI surface.</p>
  </body>
</html>
"""


class UiConfig(PluginConfig):
    """Configuration for ``Ui``."""

    directory: Path = Path("ui/dist")
    """Path to the built Vite output directory containing ``index.html`` and ``assets/``.
    Relative paths resolve against the deployment root (``ctx.root``)."""


class Ui(Plugin[UiConfig]):
    """Firebox plugin serving the built Kindling UI bundle over ``RestApp``."""

    needs = (RestApp,)

    async def mount(self, ctx: Context) -> None:
        dist = self.config.directory
        if not dist.is_absolute():
            dist = (ctx.root / dist).resolve()
        else:
            dist = dist.resolve()

        router = APIRouter(include_in_schema=False)

        @router.get("/")
        def index():
            entry = dist / "index.html"
            if not entry.is_file():
                return HTMLResponse(_MISSING_BUNDLE_HTML, status_code=503)
            return FileResponse(entry, media_type="text/html", headers={"Cache-Control": "no-cache"})

        @router.get("/assets/{file_path:path}")
        def asset(file_path: str):
            assets_dir = (dist / "assets").resolve()
            if not assets_dir.is_dir():
                raise HTTPException(status_code=404, detail="Not Found")
            target = (assets_dir / file_path).resolve()
            if not target.is_relative_to(assets_dir) or not target.is_file():
                raise HTTPException(status_code=404, detail="Not Found")
            return FileResponse(target, headers={"Cache-Control": "public, max-age=31536000, immutable"})

        await ctx.enter(ctx.get(RestApp).include(router))
