"""Shared fixtures for the QA suite (document + plugin flows).

Run from the repo root:  python -m pytest tests/qa -q
Fixed BUG-ID checks are ordinary regression tests. Do not keep strict-xfail
markers on fixed defects; preserve markers only for explicitly unresolved cases.
"""
from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# Each microservice owns a top-level `package`; keep chat first (same as tests/backend).
for entry in reversed([ROOT / "chat", ROOT / "sharedlib", ROOT / "user", ROOT / "session"]):
    if str(entry) in sys.path:
        sys.path.remove(str(entry))
    sys.path.insert(0, str(entry))


def _load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod  # required by @dataclass(slots=True)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture(scope="session")
def extractor():
    """Gateway extractor, loaded by path to avoid the duplicate `package` namespace."""
    pytest.importorskip("pypdf")
    return _load("qa_document_extractor", ROOT / "rest_api/package/app/document_extractor.py")
