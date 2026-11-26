"""Small shared-disk staging for document ingestion.

RabbitMQ carries control metadata only; extracted document content stays on the
shared Docker volume so large Office/PDF files cannot exceed broker frame limits.
"""
from __future__ import annotations
import json
import os
import tempfile
from pathlib import Path

ROOT = Path(os.getenv("INGEST_STAGING_ROOT", "/data/ingest")).resolve()


def stage(payload: dict) -> str:
    ROOT.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix="ingest-", suffix=".json", dir=ROOT)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
        final = ROOT / f"{payload['doc_id']}.json"
        os.replace(temp_name, final)
        return final.as_posix()
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
