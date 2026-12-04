"""The protocol document that the deployment loads is the one that
Tinderbox's command makes of its charter, with a verdict that shows it
safe."""

from __future__ import annotations

import json

from tinderbox.runtime import document_of

from conftest import APP


def test_the_document_is_its_charter() -> None:
    made = document_of((APP / "protocols" / "work.charter").read_text(encoding="utf-8"))
    kept = json.loads((APP / "protocols" / "work.protocol.json").read_text(encoding="utf-8"))
    assert json.loads(json.dumps(made)) == kept
    [verdict] = kept["head"]["verdicts"]
    assert verdict["safe"]["shown"] is True
    assert verdict["completes"]["verdict"] == "proved"
