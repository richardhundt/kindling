"""Each protocol document that the deployment loads is the one that
Tinderbox's command makes of its charter, with a verdict that shows it
safe."""

from __future__ import annotations

import json

import pytest

from tinderbox.runtime import compile_protocol

from conftest import APP


@pytest.mark.parametrize("name", ["work", "plan", "triage", "integrate", "slice"])
def test_the_document_is_its_charter(name: str) -> None:
    made = compile_protocol((APP / "protocols" / f"{name}.charter").read_text(encoding="utf-8"))
    kept = json.loads((APP / "protocols" / f"{name}.protocol.json").read_text(encoding="utf-8"))
    assert json.loads(json.dumps(made)) == kept
    [verdict] = kept["head"]["verdicts"]
    assert verdict["safe"]["shown"] is True


def test_work_completes_and_a_plan_with_no_proposal_does_not() -> None:
    """``Work`` is shown to complete: from each state that it can reach, a
    state in which every public binding is bound, ``outcome`` among them, can
    be reached (charter's specification, 8.3, "completes").  ``Plan`` is
    not: a plan that is asked for and finished with no proposal has no
    task's key, so no binding of it is whole (9.7, DON-1).  Friction 017."""
    work = json.loads((APP / "protocols" / "work.protocol.json").read_text(encoding="utf-8"))
    assert work["head"]["verdicts"][0]["completes"]["verdict"] == "proved"
    assert "outcome" in {one["name"] for one in work["body"]["parameters"] if not one.get("private", False)}
    triage = json.loads((APP / "protocols" / "triage.protocol.json").read_text(encoding="utf-8"))
    assert triage["head"]["verdicts"][0]["completes"]["verdict"] == "proved"
    assert {"band", "decision"} <= {one["name"] for one in triage["body"]["parameters"] if not one.get("private", False)}
    integrate = json.loads((APP / "protocols" / "integrate.protocol.json").read_text(encoding="utf-8"))
    assert integrate["head"]["verdicts"][0]["completes"]["verdict"] == "proved"
    assert "outcome" in {one["name"] for one in integrate["body"]["parameters"] if not one.get("private", False)}
    slice_proto = json.loads((APP / "protocols" / "slice.protocol.json").read_text(encoding="utf-8"))
    assert slice_proto["head"]["verdicts"][0]["completes"]["verdict"] == "proved"
    assert "outcome" in {one["name"] for one in slice_proto["body"]["parameters"] if not one.get("private", False)}
    plan = json.loads((APP / "protocols" / "plan.protocol.json").read_text(encoding="utf-8"))
    completes = plan["head"]["verdicts"][0]["completes"]
    assert completes["verdict"] == "refuted"
    assert [step["message"] for step in completes["run"] if step["move"] == "send"] == ["Ask", "Finish"]


def test_a_path_of_work_that_ends_without_outcome_is_refuted() -> None:
    """The verdict tells a path that ends with ``outcome`` unbound: with
    ``Dropped`` binding something else, the verifier refutes completion
    and gives that path, so ``proved`` above says that every path binds
    it."""
    charter = (APP / "protocols" / "work.charter").read_text(encoding="utf-8")
    dropped = "    workshop -> lead.Dropped {\n      in passId;\n      in taskId;\n      in dropReason;\n      out outcome;\n"
    assert dropped in charter
    made = json.loads(json.dumps(compile_protocol(charter.replace(dropped, dropped.replace("out outcome", "out merge")))))
    completes = made["head"]["verdicts"][0]["completes"]
    assert completes["verdict"] == "refuted"
    assert [step["message"] for step in completes["run"] if step["move"] == "send"][-2:] == ["Drop", "Dropped"]
