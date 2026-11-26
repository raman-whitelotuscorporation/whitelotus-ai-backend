"""Lean CPU ingestion: chunk -> batched embeddings -> PgVector."""
from __future__ import annotations
import hashlib
import json
import logging
import uuid
from typing import Optional
from package.app.settings import settings
from package.app.managers.vector_store import embed, get_pool

logger = logging.getLogger(__name__)


def _chunk_text(text: str) -> list[str]:
    words = text.split()
    size = max(settings.RAG_CHUNK_SIZE, 50)
    overlap = min(settings.RAG_CHUNK_OVERLAP, size // 3)
    step = max(1, size - overlap)
    chunks: list[str] = []
    i = 0
    while i < len(words):
        chunk = " ".join(words[i:i + size]).strip()
        if chunk:
            chunks.append(chunk)
        # Stop once the window reaches the end. The old range() loop emitted an extra
        # tail chunk fully contained in the previous one, wasting top-K retrieval slots.
        if i + size >= len(words):
            break
        i += step
    return chunks


_PACKABLE_ELEMENTS = {"heading", "paragraph"}


def _pack_segments(segments: list[dict]) -> list[dict]:
    """Merge consecutive DOCX heading/paragraph segments into retrieval-sized units.

    The extractor emits ONE segment per paragraph and ingestion chunked every segment
    separately, so a "150 word" setting produced one tiny chunk per paragraph and the
    top-K evidence was a handful of orphaned sentences. Headings start a new unit and
    are repeated at the start of continuation units so each chunk keeps its section
    context. Tables, sheets, slides, OCR text and PDF pages are NOT merged: their
    metadata (table/row, sheet, slide, page) is the citation anchor.
    """
    size = max(settings.RAG_CHUNK_SIZE, 50)
    packed: list[dict] = []
    buf: list[str] = []
    words = 0
    first_meta: dict = {}
    heading = ""

    def flush() -> None:
        nonlocal buf, words, first_meta
        if buf:
            meta = dict(first_meta)
            if heading:
                meta.setdefault("heading", heading[:200])
            packed.append({"text": "\n\n".join(buf), "metadata": meta})
        buf, words, first_meta = [], 0, {}

    for segment in segments:
        text = str(segment.get("text") or "").strip()
        if not text:
            continue
        meta = dict(segment.get("metadata") or {})
        element = meta.get("element")
        if element not in _PACKABLE_ELEMENTS:
            flush()
            packed.append({"text": text, "metadata": meta})
            continue
        n_words = len(text.split())
        if element == "heading":
            flush()
            heading = text
        elif buf and words + n_words > size:
            flush()
            if heading:  # carry section context into the continuation unit
                buf, words = [heading], len(heading.split())
        if not first_meta:
            first_meta = meta
        buf.append(text)
        words += n_words
    flush()
    return packed


def compute_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


async def ingest_text_with_id(
    text: str,
    source: str,
    doc_id: str,
    user_id: Optional[str] = None,
    page_chunks: Optional[list[tuple[str, int]]] = None,
    segments: Optional[list[dict]] = None,
) -> tuple[str, int]:
    all_chunks: list[tuple[str, dict]] = []
    if segments:
        segments = _pack_segments(segments)
        for segment in segments:
            content = str(segment.get("text") or "").strip()
            if not content: continue
            metadata = dict(segment.get("metadata") or {})
            all_chunks.extend((chunk, metadata) for chunk in _chunk_text(content))
    elif page_chunks:
        for page_text, page_num in page_chunks:
            all_chunks.extend((chunk, {"page": page_num}) for chunk in _chunk_text(str(page_text)))
    else:
        all_chunks.extend((chunk, {}) for chunk in _chunk_text(text))

    if not all_chunks:
        raise ValueError("No content to ingest after chunking.")

    texts = [chunk for chunk, _ in all_chunks]
    embeddings: list[list[float]] = []
    for start in range(0, len(texts), settings.EMBED_BATCH_SIZE):
        embeddings.extend(embed(texts[start:start + settings.EMBED_BATCH_SIZE], is_query=False))

    pool = await get_pool()
    rows = [
            (
                f"{doc_id}_{i}", doc_id, source, i, chunk_text,
                f"[{','.join(str(v) for v in embeddings[i])}]", user_id,
                meta.get("page"), json.dumps(meta, ensure_ascii=False),
            )
            for i, (chunk_text, meta) in enumerate(all_chunks)
        ]
    async with pool.acquire() as conn:
        await conn.executemany(
            f"""
                INSERT INTO {settings.PGVECTOR_TABLE}
                    (chunk_id, doc_id, source, chunk_index, content, embedding, user_id, page_number, metadata)
                VALUES ($1,$2,$3,$4,$5,$6::vector,$7,$8,$9::jsonb)
                ON CONFLICT (chunk_id) DO NOTHING
                """,
            rows,
        )
    return doc_id, len(all_chunks)


async def ingest_text(text: str, source: str, user_id: Optional[str] = None) -> tuple[str, int]:
    return await ingest_text_with_id(text, source, str(uuid.uuid4()), user_id=user_id)


async def delete_document(doc_id: str, tenant_id: str) -> int:
    """Delete chunks only when metadata proves the document belongs to tenant_id."""
    if not doc_id or not tenant_id:
        raise ValueError("doc_id and tenant_id are required")
    pool = await get_pool()
    async with pool.acquire() as conn:
        result = await conn.execute(
            f"""DELETE FROM {settings.PGVECTOR_TABLE} AS chunk
                USING documents AS document
                WHERE chunk.doc_id = $1
                  AND document.doc_id = chunk.doc_id
                  AND document.tenant_id = $2""",
            doc_id, tenant_id,
        )
    return int(result.split()[-1])
