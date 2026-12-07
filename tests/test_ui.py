"""Tests for kindling.ui:Ui static UI bundle plugin."""

from __future__ import annotations

from pathlib import Path

import httpx
from firebox import Context, Kernel, Plugin

from kindling.ui import Ui, UiConfig
from tinderbox.gate import Gate
from tinderbox.identity import Identity
from tinderbox.rest import RestApp


def _rest_stub(rest: RestApp) -> Plugin:
    class _RestStub(Plugin):
        provides = (RestApp,)

        async def mount(self, ctx: Context) -> None:
            ctx.provide(RestApp, rest)

    return _RestStub()


async def test_ui_serves_bundle_and_blocks_traversal(tmp_path: Path) -> None:
    dist = tmp_path / "dist"
    assets = dist / "assets"
    assets.mkdir(parents=True)
    (dist / "index.html").write_text("<!doctype html><html><body>kindling-ui</body></html>", encoding="utf-8")
    (assets / "index-abc123.js").write_text("console.log('ok');", encoding="utf-8")
    (tmp_path / "secret.txt").write_text("top-secret", encoding="utf-8")

    identity = Identity.create(tmp_path / "identity")
    gate = Gate.create(tmp_path / "gate")
    try:
        rest = RestApp(identity, gate, title="Test")
        kernel = Kernel({"rest": _rest_stub(rest), "ui": Ui(UiConfig(directory=dist))}, root=tmp_path)
        async with kernel:
            transport = httpx.ASGITransport(app=rest.serving())
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                root_resp = await client.get("/")
                assert root_resp.status_code == 200
                assert "kindling-ui" in root_resp.text
                assert root_resp.headers["cache-control"] == "no-cache"

                js_resp = await client.get("/assets/index-abc123.js")
                assert js_resp.status_code == 200
                assert "console.log('ok')" in js_resp.text
                assert "immutable" in js_resp.headers["cache-control"]

                # Path traversal and missing files return 404.
                assert (await client.get("/assets/../secret.txt")).status_code == 404
                assert (await client.get("/assets/missing.js")).status_code == 404

                # OpenAPI schema is unaffected and omits UI routes.
                schema = (await client.get("/openapi.json")).json()
                assert "/" not in schema["paths"]
                assert "/assets/{file_path}" not in schema["paths"]
    finally:
        identity.close()
        gate.close()


async def test_ui_returns_503_when_bundle_not_built(tmp_path: Path) -> None:
    identity = Identity.create(tmp_path / "identity")
    gate = Gate.create(tmp_path / "gate")
    try:
        rest = RestApp(identity, gate, title="Test")
        kernel = Kernel({"rest": _rest_stub(rest), "ui": Ui(UiConfig(directory=tmp_path / "missing-dist"))}, root=tmp_path)
        async with kernel:
            transport = httpx.ASGITransport(app=rest.serving())
            async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
                resp = await client.get("/")
                assert resp.status_code == 503
                assert "pnpm run build" in resp.text
                assert (await client.get("/assets/anything.js")).status_code == 404
    finally:
        identity.close()
        gate.close()
