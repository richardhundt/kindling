"""Iteration 13: ``kindling`` Typer CLI against a live offline deployment."""

from __future__ import annotations

import json

from typer.testing import CliRunner

from conftest import Deployment, until
from kindling.cli import app
from people import Json, signed_in

runner = CliRunner()


async def test_cli_end_to_end_commands(deployment: Deployment) -> None:
    """Exercise ``status``, ``models``, ``projects``, ``create --triage``,
    ``dep add``, ``tasks``, ``ready``, ``show``, and ``assign`` via the CLI."""
    olga_key = str(deployment.data / "keys" / "olga")
    oscar_key = str(deployment.data / "keys" / "oscar")
    api = deployment.url

    # Seed one project via HTTP so CLI commands have a project to operate on.
    async with signed_in(deployment, "olga", "Work/lead") as olga:
        assert (await olga.client.put("/entities/Project/P-1", json={"project_id": "P-1", "name": "Demo"})).status_code == 200

        # 1. status & models (as oscar)
        res_status = runner.invoke(app, ["status", "--api", api, "--as", "oscar", "--key", oscar_key, "--json"])
        assert res_status.exit_code == 0, res_status.output
        snap = json.loads(res_status.output)
        assert any(p["id"] == "health" and p["state"] == "active" for p in snap["parts"])
        assert snap["parked"] == []

        res_models = runner.invoke(app, ["models", "--api", api, "--as", "oscar", "--key", oscar_key])
        assert res_models.exit_code == 0, res_models.output

        # 2. projects
        res_proj = runner.invoke(app, ["projects", "--api", api, "--as", "olga", "--key", olga_key])
        assert res_proj.exit_code == 0 and "P-1" in res_proj.output and "Demo" in res_proj.output

        # 3. create two tasks (T-1 with --triage, T-2 depending on T-1)
        res_c1 = runner.invoke(
            app,
            [
                "create", "P-1", "Fix empty parser crash",
                "--id", "T-1",
                "--brief", "Return [] when parse() receives empty input and add a unit test.",
                "--triage",
                "--api", api, "--as", "olga", "--key", olga_key,
            ],
        )
        assert res_c1.exit_code == 0 and "submitted to Triage" in res_c1.output, res_c1.output

        res_c2 = runner.invoke(
            app,
            ["create", "P-1", "Follow-up docs", "--id", "T-2", "--brief", "Document the empty input behavior.", "--api", api, "--as", "olga", "--key", olga_key],
        )
        assert res_c2.exit_code == 0, res_c2.output

        res_dep = runner.invoke(app, ["dep", "add", "T-2", "T-1", "--api", api, "--as", "olga", "--key", olga_key])
        assert res_dep.exit_code == 0 and "depends on T-1" in res_dep.output

        # Wait for T-1 to finish Triage so `show` displays triage metadata.
        async def triaged() -> Json | None:
            props = await olga.task("T-1")
            return props if props.get("triage_band") == "auto" else None

        await until(triaged, "CLI-created T-1 to finish Triage")

        # 4. ready: T-1 is ready, T-2 is blocked by T-1!
        res_ready = runner.invoke(app, ["ready", "--project", "P-1", "--api", api, "--as", "olga", "--key", olga_key, "--json"])
        assert res_ready.exit_code == 0, res_ready.output
        assert [t["id"] for t in json.loads(res_ready.output)] == ["T-1"]

        # 5. tasks & show
        res_tasks = runner.invoke(app, ["tasks", "--project", "P-1", "--api", api, "--as", "olga", "--key", olga_key])
        assert res_tasks.exit_code == 0 and "T-1" in res_tasks.output and "blocked (T-1)" in res_tasks.output

        res_show = runner.invoke(app, ["show", "T-1", "--api", api, "--as", "olga", "--key", olga_key])
        assert res_show.exit_code == 0 and "Triage:" in res_show.output and "band=auto" in res_show.output

        # 6. assign T-1 to Work -> Workshop + Worker seal it!
        res_assign = runner.invoke(app, ["assign", "T-1", "--api", api, "--as", "olga", "--key", olga_key])
        assert res_assign.exit_code == 0 and "Assigned T-1.p1" in res_assign.output, res_assign.output

        async def sealed() -> Json | None:
            props = await olga.task("T-1")
            return props if props.get("commit") else None

        await until(sealed, "CLI-assigned T-1 to reach Sealed")
