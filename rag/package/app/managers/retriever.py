"""Tenant-safe hybrid retrieval with lexical/vector fusion and relevance gating."""
from __future__ import annotations

import asyncio
import hashlib
import json
import threading
import time
from typing import Any
import logging
from dataclasses import dataclass
from typing import Optional

from package.app.managers.vector_store import embed, get_pool
from package.app.settings import settings
from sharedlib.schemas.schemas import SearchResult

logger = logging.getLogger(__name__)
_redis_client = None

# The cross-encoder is optional and can be expensive to load. Keep one instance
# per RAG worker instead of constructing it for every search. If initialization
# fails (for example, a model download is temporarily unavailable), throttle
# retries so each query does not repeatedly pay the same failure cost.
_reranker = None
_reranker_lock = threading.Lock()
_reranker_retry_after = 0.0
_RERANKER_RETRY_DELAY_SECONDS = 60.0


def _get_reranker():
    global _reranker, _reranker_retry_after
    if _reranker is not None:
        return _reranker
    now = time.monotonic()
    if now < _reranker_retry_after:
        return None
    with _reranker_lock:
        if _reranker is not None:
            return _reranker
        now = time.monotonic()
        if now < _reranker_retry_after:
            return None
        try:
            from fastembed.rerank.cross_encoder import TextCrossEncoder
            _reranker = TextCrossEncoder(model_name=settings.RAG_RERANK_MODEL)
            _reranker_retry_after = 0.0
            logger.info("RAG reranker loaded model=%s", settings.RAG_RERANK_MODEL)
        except Exception as exc:
            _reranker_retry_after = time.monotonic() + _RERANKER_RETRY_DELAY_SECONDS
            logger.warning(
                "RAG reranker initialization failed; using hybrid ranking and retrying after cooldown error_type=%s",
                type(exc).__name__,
            )
            return None
    return _reranker


@dataclass(slots=True)
class RetrievalResult:
    status: str
    results: list[SearchResult]
    error: str | None = None


def invalidate_search_cache() -> None:
    client = None
    try:
        import redis

        client = redis.Redis.from_url(settings.REDIS_URL, decode_responses=True)
        for key in client.scan_iter(match="rag:search:*"):
            client.delete(key)
    except Exception as exc:
        logger.warning("RAG search-cache invalidation failed: %s", exc)
    finally:
        if client is not None:
            try:
                client.close()
            except Exception as exc:
                logger.debug("RAG search-cache client close failed: %s", exc)


def _get_redis():
    global _redis_client
    if _redis_client is None:
        try:
            import redis.asyncio as aioredis
            _redis_client = aioredis.from_url(
                settings.REDIS_URL, decode_responses=True,
                socket_connect_timeout=1.5, socket_timeout=1.5,
            )
        except Exception as exc:
            logger.debug("Redis cache unavailable: %s", exc)
    return _redis_client


async def close_search_cache() -> None:
    """Close the long-lived async Redis cache client during worker shutdown."""
    global _redis_client
    client, _redis_client = _redis_client, None
    if client is not None:
        try:
            await client.aclose()
        except Exception as exc:
            logger.debug("RAG search-cache client close failed: %s", exc)

def normalize_metadata(value: Any) -> dict:
    if isinstance(value, dict):
        return value

    if isinstance(value, str):
        try:
            parsed = json.loads(value)
        except (json.JSONDecodeError, TypeError):
            return {}
        return parsed if isinstance(parsed, dict) else {}

    return {}



def _cache_key(query: str, user_id: Optional[str], role: str, tenant_id: str, top_k: int, source: Optional[str], ids: Optional[list]) -> str:
    raw = f"{tenant_id}:{query}:{user_id}:{role}:{top_k}:{source}:{','.join(sorted(str(v) for v in (ids or [])))}"
    return "rag:search:" + hashlib.sha256(raw.encode()).hexdigest()


def _access_filter(role: str) -> str:
    # Keep $3 explicitly typed for ADMIN queries too. The caller always binds
    # user_id as the third argument, even when the ADMIN access rule is open.
    access = (
        "d.user_id = $3::text OR d.company_visible = TRUE"
        if role != "ADMIN"
        else "($3::text IS NULL OR $3::text IS NOT NULL)"
    )
    return (
        "EXISTS (SELECT 1 FROM documents d "
        "WHERE d.doc_id=c.doc_id AND d.tenant_id=$4::text "
        f"AND ({access}) "
        "AND ($5::text IS NULL OR lower(d.source) % lower($5::text) "
        "OR similarity(lower(d.source), lower($5::text)) >= $6::float8) "
        "AND ($7::text[] IS NULL OR d.doc_id=ANY($7::text[])))"
    )


def _access_filter_completed(role: str) -> str:
    """Same as _access_filter but also requires the document to be COMPLETED."""
    # Keep $3 explicitly typed for ADMIN queries too. The caller always binds
    # user_id as the third argument, even when the ADMIN access rule is open.
    access = (
        "d.user_id = $3::text OR d.company_visible = TRUE"
        if role != "ADMIN"
        else "($3::text IS NULL OR $3::text IS NOT NULL)"
    )
    return (
        "EXISTS (SELECT 1 FROM documents d "
        "WHERE d.doc_id=c.doc_id AND d.tenant_id=$4::text "
        f"AND ({access}) "
        "AND d.status = 'COMPLETED' "
        "AND ($5::text IS NULL OR lower(d.source) % lower($5::text) "
        "OR similarity(lower(d.source), lower($5::text)) >= $6::float8) "
        "AND ($7::text[] IS NULL OR d.doc_id=ANY($7::text[])))"
    )


async def _semantic(conn, vec: str, top_k: int, user_id: str, role: str, source: Optional[str], ids: Optional[list], tenant_id: str) -> list:
    return await conn.fetch(
        f"""SELECT c.chunk_id,c.doc_id,c.source,c.content,c.page_number,c.metadata,
                   1-(c.embedding <=> $1::vector) AS score
            FROM {settings.PGVECTOR_TABLE} c
            WHERE {_access_filter_completed(role)}
            ORDER BY c.embedding <=> $1::vector LIMIT $2""",
        vec, top_k, user_id, tenant_id, source, settings.RAG_DOC_TRGM_THRESHOLD, ids or None,
    )


async def _lexical(conn, query: str, top_k: int, user_id: str, role: str, source: Optional[str], ids: Optional[list], tenant_id: str) -> list:
    return await conn.fetch(
        f"""SELECT c.chunk_id,c.doc_id,c.source,c.content,c.page_number,c.metadata,
                   ts_rank_cd(to_tsvector('english',c.content),plainto_tsquery('english',$1)) AS score
            FROM {settings.PGVECTOR_TABLE} c
            WHERE {_access_filter_completed(role)}
              AND to_tsvector('english',c.content) @@ plainto_tsquery('english',$1)
            ORDER BY score DESC LIMIT $2""",
        query, top_k, user_id, tenant_id, source, settings.RAG_DOC_TRGM_THRESHOLD, ids or None,
    )


def _rrf(semantic: list, lexical: list, k: int = 60) -> list[dict]:
    scores: dict[str, float] = {}
    rows: dict[str, dict] = {}
    for rank, row in enumerate(semantic):
        cid = str(row["chunk_id"])
        rows.setdefault(cid, dict(row))
        rows[cid]["semantic_score"] = max(float(rows[cid].get("semantic_score") or 0.0), float(row.get("score") or 0.0))
        scores[cid] = scores.get(cid, 0.0) + 1 / (k + rank + 1)
    for rank, row in enumerate(lexical):
        cid = str(row["chunk_id"])
        rows.setdefault(cid, dict(row))
        rows[cid]["lexical_score"] = max(float(rows[cid].get("lexical_score") or 0.0), float(row.get("score") or 0.0))
        scores[cid] = scores.get(cid, 0.0) + 0.85 / (k + rank + 1)
    return [
        dict(rows[cid], score=round(scores[cid], 6))
        for cid in sorted(scores, key=scores.get, reverse=True)
    ]


async def search_result(
    query: str, top_k: int = settings.RAG_TOP_K, user_id: Optional[str] = None,
    user_role: str = "MEMBER", source_filter: Optional[str] = None,
    document_ids: Optional[list] = None, tenant_id: Optional[str] = None,
) -> RetrievalResult:
    request_started = time.perf_counter()
    query = str(query or "").strip()[:4000]
    tenant_id = str(tenant_id or "").strip()[:64]
    if not query or not user_id or not tenant_id:
        return RetrievalResult(status="empty", results=[])

    key = _cache_key(query, user_id, user_role, tenant_id, top_k, source_filter, document_ids)
    if settings.RAG_CACHE_ENABLED:
        try:
            cache = _get_redis()
            raw = await cache.get(key) if cache else None
            if raw:
                cached = [SearchResult(**row) for row in json.loads(raw)]
                if cached:
                    logger.debug(
                        "rag_search_complete cache_hit=true total_ms=%.1f results=%d",
                        (time.perf_counter() - request_started) * 1000,
                        len(cached),
                    )
                    return RetrievalResult(status="ok", results=cached)
        except Exception as exc:
            logger.debug("RAG search-cache read failed: %s", exc)

    embedding_ms = 0.0
    semantic_ms = 0.0
    lexical_ms = 0.0
    reranker_ms = 0.0
    try:
        stage_started = time.perf_counter()
        vector = embed([query], is_query=True)[0]
        embedding_ms = (time.perf_counter() - stage_started) * 1000
        vec = "[" + ",".join(map(str, vector)) + "]"
        pool = await get_pool()
        async with pool.acquire() as conn:
            stage_started = time.perf_counter()
            semantic = await _semantic(conn, vec, top_k, user_id, user_role, source_filter, document_ids, tenant_id)
            semantic_ms = (time.perf_counter() - stage_started) * 1000
            lexical_status = "ok"
            try:
                stage_started = time.perf_counter()
                lexical = await _lexical(conn, query, top_k, user_id, user_role, source_filter, document_ids, tenant_id)
                lexical_ms = (time.perf_counter() - stage_started) * 1000
            except Exception as exc:
                logger.warning("lexical retrieval failed: %s", exc)
                lexical = []
                lexical_status = "partial"
    except Exception as exc:
        logger.exception("semantic retrieval failed")
        logger.info(
            "rag_search_complete cache_hit=false status=error embedding_ms=%.1f semantic_ms=%.1f lexical_ms=%.1f total_ms=%.1f error_type=%s",
            embedding_ms, semantic_ms, lexical_ms,
            (time.perf_counter() - request_started) * 1000, type(exc).__name__,
        )
        return RetrievalResult(status="error", results=[], error="Document retrieval is temporarily unavailable.")

    fused = _rrf(list(semantic), list(lexical))
    if not fused:
        logger.info(
            "rag_search_complete cache_hit=false status=empty results=0 embedding_ms=%.1f semantic_ms=%.1f lexical_ms=%.1f total_ms=%.1f",
            embedding_ms, semantic_ms, lexical_ms,
            (time.perf_counter() - request_started) * 1000,
        )
        return RetrievalResult(status="empty", results=[])

    gated = [
        row for row in fused
        if float(row.get("semantic_score") or 0.0) >= settings.RAG_MIN_SEMANTIC_SCORE
        or float(row.get("lexical_score") or 0.0) >= settings.RAG_MIN_LEXICAL_SCORE
    ]
    candidates = [
        SearchResult(
            chunk_id=row["chunk_id"], doc_id=row["doc_id"], source=row["source"],
            content=row["content"], score=float(row["score"]),
            page_number=row.get("page_number"), metadata=normalize_metadata(row.get("metadata")) or {},
        )
        for row in gated[:settings.RAG_FINAL_K]
    ]
    if not candidates:
        empty_status = "partial" if lexical_status == "partial" else "empty"
        logger.info(
            "rag_search_complete cache_hit=false status=%s results=0 embedding_ms=%.1f semantic_ms=%.1f lexical_ms=%.1f total_ms=%.1f",
            empty_status, embedding_ms, semantic_ms, lexical_ms,
            (time.perf_counter() - request_started) * 1000,
        )
        return RetrievalResult(status=empty_status, results=[])

    if settings.RAG_RERANK_ENABLED and len(candidates) > 1:
        try:
            # Loading and CPU inference are synchronous operations. Run them off
            # the event loop so concurrent requests can continue doing I/O.
            stage_started = time.perf_counter()
            reranker = await asyncio.to_thread(_get_reranker)
            if reranker is not None:
                scores = list(await asyncio.to_thread(
                    reranker.rerank, query, [candidate.content for candidate in candidates]
                ))
                candidates = [
                    candidate for _, candidate in sorted(
                        zip(scores, candidates), key=lambda item: item[0], reverse=True
                    )[:settings.RAG_RERANK_TOP_K]
                ]
            reranker_ms = (time.perf_counter() - stage_started) * 1000
        except Exception as exc:
            logger.warning("reranker unavailable; using hybrid order error_type=%s", type(exc).__name__)

    status = "partial" if lexical_status == "partial" else "ok"
    if status == "ok" and settings.RAG_CACHE_ENABLED:
        try:
            cache = _get_redis()
            if cache:
                await cache.setex(key, settings.RAG_CACHE_TTL, json.dumps([r.model_dump() for r in candidates]))
        except Exception as exc:
            logger.debug("RAG search-cache write failed: %s", exc)
    logger.info(
        "rag_search_complete cache_hit=false status=%s results=%d embedding_ms=%.1f semantic_ms=%.1f lexical_ms=%.1f reranker_ms=%.1f total_ms=%.1f",
        status, len(candidates), embedding_ms, semantic_ms, lexical_ms, reranker_ms,
        (time.perf_counter() - request_started) * 1000,
    )
    return RetrievalResult(status=status, results=candidates)


async def search(
    query: str, top_k: int = settings.RAG_TOP_K, user_id: Optional[str] = None,
    user_role: str = "MEMBER", source_filter: Optional[str] = None,
    document_ids: Optional[list] = None, tenant_id: Optional[str] = None,
) -> list[SearchResult]:
    result = await search_result(
        query, top_k=top_k, user_id=user_id, user_role=user_role,
        source_filter=source_filter, document_ids=document_ids, tenant_id=tenant_id,
    )
    if result.status == "error":
        raise RuntimeError(result.error or "Document retrieval failed")
    return result.results


async def find_documents_mentioning_rows(
    term: str, user_id: str, user_role: str, tenant_id: str, limit: int, offset: int,
) -> tuple[list[dict[str, Any]], int]:
    """Aggregate exact lexical chunk hits by accessible document.

    Matching uses the same English ``to_tsvector`` / ``plainto_tsquery``
    expressions as ``_lexical``; counts are complete for the tenant-visible corpus.
    """
    term = str(term or "").strip()[:1000]
    if not term or not user_id or not tenant_id:
        return [], 0
    pool = await get_pool()
    async with pool.acquire() as conn:
        where = (
            "d.tenant_id = $2::text AND d.status = 'COMPLETED' "
            "AND (d.user_id = $3::text OR d.company_visible = TRUE OR $4::bool) "
            "AND to_tsvector('english', c.content) @@ plainto_tsquery('english', $1)"
        )
        total = await conn.fetchval(
            f"""SELECT COUNT(*) FROM (
                    SELECT d.doc_id
                    FROM {settings.PGVECTOR_TABLE} c
                    JOIN documents d ON d.doc_id = c.doc_id
                    WHERE {where}
                    GROUP BY d.doc_id
                ) matched""",
            term, tenant_id, user_id, str(user_role or "MEMBER").upper() == "ADMIN",
        )
        rows = await conn.fetch(
            f"""SELECT d.doc_id, d.source, COUNT(*)::bigint AS hit_count
                FROM {settings.PGVECTOR_TABLE} c
                JOIN documents d ON d.doc_id = c.doc_id
                WHERE {where}
                GROUP BY d.doc_id, d.source
                ORDER BY hit_count DESC, lower(d.source) ASC, d.doc_id ASC
                LIMIT $5 OFFSET $6""",
            term, tenant_id, user_id, str(user_role or "MEMBER").upper() == "ADMIN", limit, offset,
        )
    return [dict(row) for row in rows], int(total or 0)
