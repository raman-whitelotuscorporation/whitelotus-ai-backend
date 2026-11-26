"""
Tests for Phase 3 — Production-Ready Knowledge Base.

Covers:
- Document model fields and status transitions
- Ingestion: valid text, valid PDF, empty doc, unsupported file, embedding failure, ChromaDB failure
- Search: existing RAG behavior not broken
- Delete: PostgreSQL + ChromaDB cleanup
- API: status codes, validation, response structure, error handling
- Duplicate detection
"""
import io
import uuid
import hashlib
import pytest

pytest.skip(
    "Legacy RAG HTTP endpoint tests target a retired FastAPI router; the current "
    "RAG service exposes RabbitMQ handler classes registered by rag_handlers.py.",
    allow_module_level=True,
)
from unittest.mock import MagicMock, patch, AsyncMock
from datetime import datetime, timezone

from fastapi.testclient import TestClient
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession

from sharedlib.db.models import Base, Document, DocumentStatus
from sharedlib.db.database import get_session
from sharedlib.schemas.schemas import DocumentInfo, IngestResponse
from package.app.handlers.rag_handlers import router
from package.app.managers.ingest import compute_hash, _chunk_text


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture
def sample_text():
    return "The quick brown fox jumps over the lazy dog. " * 30


@pytest.fixture
def sample_hash(sample_text):
    return hashlib.sha256(sample_text.encode()).hexdigest()


# ── Unit: Document model ───────────────────────────────────────────────────────

class TestDocumentModel:
    def test_default_status_is_pending(self):
        # SQLAlchemy column defaults apply at flush time, not at Python construction.
        # Explicitly setting PENDING is the correct usage pattern.
        doc = Document(
            doc_id=str(uuid.uuid4()),
            source="test.txt",
            chunk_count=0,
            status=DocumentStatus.PENDING,
        )
        assert doc.status == DocumentStatus.PENDING

    def test_status_transitions(self):
        doc = Document(doc_id=str(uuid.uuid4()), source="test.txt", chunk_count=0)
        doc.status = DocumentStatus.PROCESSING
        assert doc.status == DocumentStatus.PROCESSING
        doc.status = DocumentStatus.COMPLETED
        assert doc.status == DocumentStatus.COMPLETED

    def test_failed_status_with_error(self):
        doc = Document(
            doc_id=str(uuid.uuid4()),
            source="bad.pdf",
            chunk_count=0,
            status=DocumentStatus.FAILED,
            error_message="PDF parse error",
        )
        assert doc.status == DocumentStatus.FAILED
        assert doc.error_message == "PDF parse error"

    def test_metadata_fields(self):
        doc = Document(
            doc_id=str(uuid.uuid4()),
            source="report.pdf",
            chunk_count=5,
            status=DocumentStatus.COMPLETED,
            file_type="pdf",
            mime_type="application/pdf",
            file_size=102400,
            content_hash="abc123",
        )
        assert doc.file_type == "pdf"
        assert doc.mime_type == "application/pdf"
        assert doc.file_size == 102400
        assert doc.content_hash == "abc123"

    def test_document_status_enum_values(self):
        assert DocumentStatus.PENDING == "PENDING"
        assert DocumentStatus.PROCESSING == "PROCESSING"
        assert DocumentStatus.COMPLETED == "COMPLETED"
        assert DocumentStatus.FAILED == "FAILED"


# ── Unit: Ingest helpers ───────────────────────────────────────────────────────

class TestIngestHelpers:
    def test_compute_hash_deterministic(self, sample_text):
        h1 = compute_hash(sample_text)
        h2 = compute_hash(sample_text)
        assert h1 == h2
        assert len(h1) == 64  # SHA-256 hex

    def test_compute_hash_different_texts(self):
        assert compute_hash("hello") != compute_hash("world")

    def test_chunk_text_basic(self, sample_text):
        chunks = _chunk_text(sample_text)
        assert len(chunks) > 0
        assert all(isinstance(c, str) for c in chunks)

    def test_chunk_text_empty(self):
        chunks = _chunk_text("   ")
        assert chunks == []

    def test_chunk_text_short(self):
        chunks = _chunk_text("hello world")
        assert len(chunks) == 1
        assert chunks[0] == "hello world"


# ── Unit: Schemas ──────────────────────────────────────────────────────────────

class TestSchemas:
    def test_document_info_has_status(self):
        info = DocumentInfo(
            doc_id="abc",
            source="test.txt",
            chunk_count=3,
            status=DocumentStatus.COMPLETED,
        )
        assert info.status == DocumentStatus.COMPLETED

    def test_ingest_response_has_status(self):
        resp = IngestResponse(
            doc_id="abc",
            source="test.txt",
            chunk_count=3,
            status=DocumentStatus.COMPLETED,
        )
        assert resp.status == DocumentStatus.COMPLETED

    def test_document_info_optional_fields(self):
        info = DocumentInfo(
            doc_id="abc",
            source="test.txt",
            chunk_count=0,
            status=DocumentStatus.PENDING,
        )
        assert info.file_type is None
        assert info.file_size is None
        assert info.updated_at is None


# ── API tests (mocked DB + vector store) ──────────────────────────────────────

def _make_app(db_override):
    app = FastAPI()
    app.include_router(router, prefix="/api/rag-svc")
    app.dependency_overrides[get_session] = db_override
    return app


def _mock_doc(
    doc_id=None,
    source="test.txt",
    chunk_count=3,
    status=DocumentStatus.COMPLETED,
    file_type="txt",
    mime_type="text/plain",
    file_size=1024,
    content_hash=None,
):
    doc = MagicMock(spec=Document)
    doc.doc_id = doc_id or str(uuid.uuid4())
    doc.source = source
    doc.chunk_count = chunk_count
    doc.status = status
    doc.file_type = file_type
    doc.mime_type = mime_type
    doc.file_size = file_size
    doc.content_hash = content_hash or compute_hash("some text")
    doc.created_at = datetime.now(timezone.utc)
    doc.updated_at = datetime.now(timezone.utc)
    doc.error_message = None
    return doc


class TestPingEndpoint:
    def test_ping(self):
        app = FastAPI()
        app.include_router(router, prefix="/api/rag-svc")
        client = TestClient(app)
        resp = client.get("/api/rag-svc/ping")
        assert resp.status_code == 200
        assert resp.json() == {"pong": True}


class TestListDocuments:
    def test_returns_document_list(self):
        doc = _mock_doc()

        async def mock_db():
            session = AsyncMock()
            result = MagicMock()
            result.scalars.return_value.all.return_value = [doc]
            session.execute = AsyncMock(return_value=result)
            yield session

        app = _make_app(mock_db)
        client = TestClient(app)
        resp = client.get("/api/rag-svc/documents")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == 1
        assert data[0]["doc_id"] == doc.doc_id
        assert data[0]["status"] == "COMPLETED"
        assert "file_type" in data[0]
        assert "file_size" in data[0]
        assert "updated_at" in data[0]

    def test_returns_empty_list(self):
        async def mock_db():
            session = AsyncMock()
            result = MagicMock()
            result.scalars.return_value.all.return_value = []
            session.execute = AsyncMock(return_value=result)
            yield session

        app = _make_app(mock_db)
        client = TestClient(app)
        resp = client.get("/api/rag-svc/documents")
        assert resp.status_code == 200
        assert resp.json() == []


class TestIngestText:
    def test_valid_text_ingest(self, sample_text):
        async def mock_db():
            session = AsyncMock()
            # No duplicate found
            no_dup = MagicMock()
            no_dup.scalars.return_value.first.return_value = None
            session.execute = AsyncMock(return_value=no_dup)
            session.add = MagicMock()
            session.commit = AsyncMock()
            session.refresh = AsyncMock()
            yield session

        with patch("package.app.handlers.rag_handlers.ingest_text_with_id", return_value=("ignored", 5)):
            app = _make_app(mock_db)
            client = TestClient(app)
            resp = client.post("/api/rag-svc/ingest", json={"text": sample_text, "source": "test_doc"})
        assert resp.status_code == 200
        data = resp.json()
        assert data["chunk_count"] == 5
        assert data["status"] == "COMPLETED"
        assert data["source"] == "test_doc"

    def test_duplicate_text_rejected(self, sample_text, sample_hash):
        existing = _mock_doc(source="original.txt", content_hash=sample_hash)

        async def mock_db():
            session = AsyncMock()
            dup_result = MagicMock()
            dup_result.scalars.return_value.first.return_value = existing
            session.execute = AsyncMock(return_value=dup_result)
            yield session

        app = _make_app(mock_db)
        client = TestClient(app)
        resp = client.post("/api/rag-svc/ingest", json={"text": sample_text, "source": "duplicate"})
        assert resp.status_code == 409
        assert "Duplicate" in resp.json()["detail"]

    def test_empty_text_rejected(self):
        app = FastAPI()
        app.include_router(router, prefix="/api/rag-svc")
        client = TestClient(app)
        resp = client.post("/api/rag-svc/ingest", json={"text": "x", "source": "s"})
        # text min_length=10 in schema
        assert resp.status_code == 422

    def test_embedding_failure_sets_failed_status(self, sample_text):
        async def mock_db():
            session = AsyncMock()
            no_dup = MagicMock()
            no_dup.scalars.return_value.first.return_value = None
            session.execute = AsyncMock(return_value=no_dup)
            session.add = MagicMock()
            session.commit = AsyncMock()
            doc_mock = _mock_doc(status=DocumentStatus.PROCESSING)
            session.refresh = AsyncMock(side_effect=lambda d: None)
            yield session

        with patch("package.app.handlers.rag_handlers.ingest_text_with_id", side_effect=RuntimeError("embed fail")):
            app = _make_app(mock_db)
            client = TestClient(app)
            resp = client.post("/api/rag-svc/ingest", json={"text": sample_text, "source": "test"})
        assert resp.status_code == 422


class TestIngestFile:
    def test_valid_txt_file(self, sample_text):
        async def mock_db():
            session = AsyncMock()
            no_dup = MagicMock()
            no_dup.scalars.return_value.first.return_value = None
            session.execute = AsyncMock(return_value=no_dup)
            session.add = MagicMock()
            session.commit = AsyncMock()
            session.refresh = AsyncMock()
            yield session

        with patch("package.app.handlers.rag_handlers.ingest_text_with_id", return_value=("ignored", 4)):
            app = _make_app(mock_db)
            client = TestClient(app)
            resp = client.post(
                "/api/rag-svc/ingest/file",
                files={"file": ("test.txt", sample_text.encode(), "text/plain")},
            )
        assert resp.status_code == 200
        data = resp.json()
        assert data["status"] == "COMPLETED"
        assert data["chunk_count"] == 4

    def test_empty_file_rejected(self):
        async def mock_db():
            session = AsyncMock()
            yield session

        app = _make_app(mock_db)
        client = TestClient(app)
        resp = client.post(
            "/api/rag-svc/ingest/file",
            files={"file": ("empty.txt", b"   ", "text/plain")},
        )
        assert resp.status_code == 400
        assert "no extractable text" in resp.json()["detail"].lower()

    def test_non_utf8_file_rejected(self):
        async def mock_db():
            session = AsyncMock()
            yield session

        app = _make_app(mock_db)
        client = TestClient(app)
        resp = client.post(
            "/api/rag-svc/ingest/file",
            files={"file": ("binary.bin", b"\xff\xfe\x00\x01", "application/octet-stream")},
        )
        assert resp.status_code == 422

    def test_duplicate_file_rejected(self, sample_text):
        existing = _mock_doc(source="original.txt", content_hash=compute_hash(sample_text))

        async def mock_db():
            session = AsyncMock()
            dup_result = MagicMock()
            dup_result.scalars.return_value.first.return_value = existing
            session.execute = AsyncMock(return_value=dup_result)
            yield session

        app = _make_app(mock_db)
        client = TestClient(app)
        resp = client.post(
            "/api/rag-svc/ingest/file",
            files={"file": ("dup.txt", sample_text.encode(), "text/plain")},
        )
        assert resp.status_code == 409


class TestDeleteDocument:
    def test_delete_success(self):
        doc = _mock_doc()

        async def mock_db():
            session = AsyncMock()
            result = MagicMock()
            result.scalars.return_value.first.return_value = doc
            session.execute = AsyncMock(return_value=result)
            session.delete = AsyncMock()
            session.commit = AsyncMock()
            yield session

        with patch("package.app.handlers.rag_handlers.delete_document", return_value=3):
            app = _make_app(mock_db)
            client = TestClient(app)
            resp = client.delete(f"/api/rag-svc/document/{doc.doc_id}")
        assert resp.status_code == 200
        data = resp.json()
        assert data["deleted"] == doc.doc_id
        assert data["chunks_removed"] == 3

    def test_delete_not_found(self):
        async def mock_db():
            session = AsyncMock()
            result = MagicMock()
            result.scalars.return_value.first.return_value = None
            session.execute = AsyncMock(return_value=result)
            yield session

        app = _make_app(mock_db)
        client = TestClient(app)
        resp = client.delete("/api/rag-svc/document/nonexistent-id")
        assert resp.status_code == 404

    def test_delete_chromadb_failure_preserves_pg_record(self):
        """If ChromaDB delete fails, we should get 500 and NOT delete from PostgreSQL."""
        doc = _mock_doc()
        pg_deleted = []

        async def mock_db():
            session = AsyncMock()
            result = MagicMock()
            result.scalars.return_value.first.return_value = doc
            session.execute = AsyncMock(return_value=result)

            async def track_delete(d):
                pg_deleted.append(d)
            session.delete = track_delete
            session.commit = AsyncMock()
            yield session

        with patch("package.app.handlers.rag_handlers.delete_document", side_effect=RuntimeError("chroma down")):
            app = _make_app(mock_db)
            client = TestClient(app)
            resp = client.delete(f"/api/rag-svc/document/{doc.doc_id}")

        assert resp.status_code == 500
        assert len(pg_deleted) == 0  # PostgreSQL record was NOT deleted


class TestSearch:
    def test_search_returns_results(self):
        from sharedlib.schemas.schemas import SearchResult
        mock_results = [
            SearchResult(chunk_id="c1", source="doc.txt", content="relevant text", score=0.9)
        ]
        app = FastAPI()
        app.include_router(router, prefix="/api/rag-svc")

        with patch("package.app.handlers.rag_handlers.search", return_value=mock_results):
            client = TestClient(app)
            resp = client.post("/api/rag-svc/search", json={"query": "relevant", "top_k": 3})
        assert resp.status_code == 200
        data = resp.json()
        assert data["query"] == "relevant"
        assert len(data["results"]) == 1
        assert data["results"][0]["score"] == 0.9

    def test_search_empty_collection(self):
        app = FastAPI()
        app.include_router(router, prefix="/api/rag-svc")

        with patch("package.app.handlers.rag_handlers.search", return_value=[]):
            client = TestClient(app)
            resp = client.post("/api/rag-svc/search", json={"query": "anything", "top_k": 3})
        assert resp.status_code == 200
        assert resp.json()["results"] == []

    def test_search_query_too_short_rejected(self):
        app = FastAPI()
        app.include_router(router, prefix="/api/rag-svc")
        client = TestClient(app)
        resp = client.post("/api/rag-svc/search", json={"query": "", "top_k": 3})
        assert resp.status_code == 422
