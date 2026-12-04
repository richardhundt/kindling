"""Each protocol document that the deployment loads is the one that
Tinderbox's command makes of its charter, with a verdict that shows it
safe."""

from __future__ import annotations

import json

import pytest

from tinderbox.runtime import document_of

from conftest import APP


@pytest.mark.parametrize("name", ["work", "plan"])
def test_the_document_is_its_charter(name: str) -> None:
    made = document_of((APP / "protocols" / f"{name}.charter").read_text(encoding="utf-8"))
    kept = json.loads((APP / "protocols" / f"{name}.protocol.json").read_text(encoding="utf-8"))
    assert json.loads(json.dumps(made)) == kept
    [verdict] = kept["head"]["verdicts"]
    assert verdict["safe"]["shown"] is True


def test_work_completes_and_a_plan_with_no_proposal_does_not() -> None:
    """``Work`` is shown to complete.  ``Plan`` is not: a plan that is asked
    for and finished with no proposal has no task's key, so no binding of
    it is whole (flint-lang's specification, 9.7, DON-1).  Friction 017."""
    work = json.loads((APP / "protocols" / "work.protocol.json").read_text(encoding="utf-8"))
    assert work["head"]["verdicts"][0]["completes"]["verdict"] == "proved"
    plan = json.loads((APP / "protocols" / "plan.protocol.json").read_text(encoding="utf-8"))
    completes = plan["head"]["verdicts"][0]["completes"]
    assert completes["verdict"] == "refuted"
    assert [step["message"] for step in completes["run"] if step["move"] == "send"] == ["Ask", "Finish"]
