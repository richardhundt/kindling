"""A charter of Kindling's to the protocol document that a deployment loads.

    _venv/bin/python apps/kindling/protocols/compile.py apps/kindling/protocols/work.charter

writes ``work.protocol.json`` beside the charter: each protocol of the
charter, with the verdict of flint-lang's verifier in it.  The runtime and
``python -m tinderbox.service load`` refuse a document that no verdict
shows safe.

No document of Tinderbox says how a charter becomes a document; this does
what ``examples/triage/triage.py`` does (friction 001).
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import flint.document
import flint.verifier.verdict
from flint.ail import Charters
from flint.document import Document, ProtocolDocument

BUDGET = 3000
"""The states that the verifier may look at, as the example has it."""


class NotSafe(ValueError):
    """The verifier's verdict does not show the protocol safe."""


def compiled(text: str, name: str, budget: int = BUDGET) -> Document:
    """The document of the protocol *name* of the charter *text*, with its
    verdict.  It is loaded once here, so a protocol that is not safe is
    refused now and not when a deployment starts."""
    document = ProtocolDocument.from_json(Charters().documents(text)[name])
    verdict: Any = flint.verifier.verdict.verdict(document.protocol, max_states=budget)  # a dict, where with_verdict asks for a Verdict; triage.py does the same
    whole = document.with_verdict(verdict).to_json()
    try:
        flint.document.load(whole)
    except ValueError as error:
        raise NotSafe(f"{name}: {error}") from error
    return whole


def main(arguments: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="A charter to its protocol document, with the verifier's verdict.")
    parser.add_argument("charter", type=Path)
    parser.add_argument("--protocol", default=None, help="the protocol of the charter; the stem of the file, capitalised, when none is named")
    parser.add_argument("--budget", type=int, default=BUDGET)
    options = parser.parse_args(arguments)
    name = options.protocol or options.charter.stem.capitalize()
    document = compiled(options.charter.read_text(encoding="utf-8"), name, options.budget)
    out = options.charter.with_name(options.charter.stem + ".protocol.json")
    out.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"wrote {out}: {name}, {document['head']['hash']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
