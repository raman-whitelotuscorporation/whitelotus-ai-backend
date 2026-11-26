"""Regression coverage for the cached optional RAG reranker."""
from __future__ import annotations

import importlib
import sys
import types

import pytest

# The unit under test needs only the module definitions. Supply small stubs for
# optional model/database dependencies when running this focused test without the
# full service dependency set installed.
if "asyncpg" not in sys.modules:
    try:
        import asyncpg  # noqa: F401
    except ImportError:
        asyncpg_stub = types.ModuleType("asyncpg")
        asyncpg_stub.Pool = object
        sys.modules["asyncpg"] = asyncpg_stub

if "fastembed" not in sys.modules:
    try:
        import fastembed  # noqa: F401
    except ImportError:
        fastembed_stub = types.ModuleType("fastembed")
        fastembed_stub.__path__ = []
        fastembed_stub.TextEmbedding = type("TextEmbedding", (), {})
        sys.modules["fastembed"] = fastembed_stub

from package.app.managers import retriever


def test_reranker_is_initialized_once_per_worker(monkeypatch):
    created = []

    class FakeReranker:
        def __init__(self, model_name):
            created.append(model_name)

        def rerank(self, query, documents):
            return list(range(len(documents)))

    fastembed_stub = sys.modules["fastembed"]
    rerank_pkg = types.ModuleType("fastembed.rerank")
    rerank_pkg.__path__ = []
    cross_encoder = types.ModuleType("fastembed.rerank.cross_encoder")
    cross_encoder.TextCrossEncoder = FakeReranker
    monkeypatch.setitem(sys.modules, "fastembed.rerank", rerank_pkg)
    monkeypatch.setitem(sys.modules, "fastembed.rerank.cross_encoder", cross_encoder)
    monkeypatch.setattr(retriever, "_reranker", None)
    monkeypatch.setattr(retriever, "_reranker_retry_after", 0.0)

    first = retriever._get_reranker()
    second = retriever._get_reranker()

    assert first is second
    assert created == [retriever.settings.RAG_RERANK_MODEL]


def test_reranker_initialization_failure_is_throttled(monkeypatch):
    class FailingReranker:
        def __init__(self, model_name):
            raise RuntimeError("simulated unavailable model")

    cross_encoder = types.ModuleType("fastembed.rerank.cross_encoder")
    cross_encoder.TextCrossEncoder = FailingReranker
    monkeypatch.setitem(sys.modules, "fastembed.rerank.cross_encoder", cross_encoder)
    monkeypatch.setattr(retriever, "_reranker", None)
    monkeypatch.setattr(retriever, "_reranker_retry_after", 0.0)

    assert retriever._get_reranker() is None
    retry_after = retriever._reranker_retry_after
    # The cooldown prevents a fresh model load attempt on every incoming query.
    assert retry_after > 0
    assert retriever._get_reranker() is None
    assert retriever._reranker_retry_after == retry_after
