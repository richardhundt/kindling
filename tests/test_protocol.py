"""The protocol document that the deployment loads is the one that its
charter compiles to, with a verdict that shows it safe."""

from __future__ import annotations

import importlib.util
import json
from types import ModuleType

from conftest import APP


def compile_module() -> ModuleType:
    spec = importlib.util.spec_from_file_location("compile", APP / "protocols" / "compile.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_document_is_its_charter() -> None:
    made = compile_module().compiled((APP / "protocols" / "work.charter").read_text(encoding="utf-8"), "Work")
    kept = json.loads((APP / "protocols" / "work.protocol.json").read_text(encoding="utf-8"))
    assert json.loads(json.dumps(made)) == kept
    [verdict] = kept["head"]["verdicts"]
    assert verdict["safe"]["shown"] is True
    assert verdict["completes"]["verdict"] == "proved"
