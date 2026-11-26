"""
Result Envelope — Source-specific result wrapping with provenance.

All tool results must be wrapped in a typed envelope that preserves:
- Source type (DOCUMENT, PLUGIN, GENERAL)
- Source ID (doc_id, plugin_name, "general")
- Tool name
- Data payload
- Metadata (chunk_ids, version, truncation)
- Provenance (trace_id, timestamp)
"""
from __future__ import annotations
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Any


class SourceType(str, Enum):
    DOCUMENT = "DOCUMENT"
    PLUGIN = "PLUGIN"
    GENERAL = "GENERAL"


@dataclass
class Provenance:
    trace_id: str
    timestamp: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    correlation_id: str = field(default_factory=lambda: str(uuid.uuid4())[:8])
    version: int = 1


@dataclass
class ResultMetadata:
    chunk_ids: list[str] = field(default_factory=list)
    doc_ids: list[str] = field(default_factory=list)
    version: int = 1
    truncated: bool = False
    source: str = ""
    plugin: str = ""
    tool: str = ""
    latency_ms: int = 0
    node_id: str = ""  # optional: execution step node_id for ledger argument matching


@dataclass
class ResultEnvelope:
    """Typed envelope for all tool results with provenance tracking."""
    source_type: SourceType
    source_id: str
    tool: str
    data: Any
    metadata: ResultMetadata
    provenance: Provenance
    error: str | None = None
    status: str = "success"  # success, error, partial, unknown
    # Internal display and execution-state details; omitted from the default API shape.
    display_text: str = ""
    execution_outcome: str = ""

    def to_dict(self) -> dict[str, Any]:
        d: dict[str, Any] = {
            "source_type": self.source_type.value,
            "source_id": self.source_id,
            "tool": self.tool,
            "data": self.data,
            "metadata": {
                "chunk_ids": self.metadata.chunk_ids,
                "doc_ids": self.metadata.doc_ids,
                "version": self.metadata.version,
                "truncated": self.metadata.truncated,
                "source": self.metadata.source,
                "plugin": self.metadata.plugin,
                "tool": self.metadata.tool,
                "latency_ms": self.metadata.latency_ms,
            },
            "provenance": {
                "trace_id": self.provenance.trace_id,
                "timestamp": self.provenance.timestamp,
                "correlation_id": self.provenance.correlation_id,
                "version": self.provenance.version,
            },
            "error": self.error,
            "status": self.status,
        }
        # Include node_id only when set so the serialised shape stays backward-compatible.
        if self.metadata.node_id:
            d["metadata"]["node_id"] = self.metadata.node_id
        return d

    @classmethod
    def from_tool_result(
        cls,
        source_type: SourceType,
        source_id: str,
        tool: str,
        data: Any,
        trace_id: str,
        chunk_ids: list[str] | None = None,
        doc_ids: list[str] | None = None,
        plugin: str = "",
        latency_ms: int = 0,
        truncated: bool = False,
        error: str | None = None,
    ) -> "ResultEnvelope":
        status = "error" if error else "success"
        metadata = ResultMetadata(
            chunk_ids=chunk_ids or [],
            doc_ids=doc_ids or [],
            version=1,
            truncated=truncated,
            source=source_id,
            plugin=plugin,
            tool=tool,
            latency_ms=latency_ms,
        )
        return cls(
            source_type=source_type,
            source_id=source_id,
            tool=tool,
            data=data,
            metadata=metadata,
            provenance=Provenance(trace_id=trace_id),
            error=error,
            status=status,
        )

    @classmethod
    def from_exception(
        cls,
        source_type: SourceType,
        source_id: str,
        tool: str,
        exc: Exception,
        trace_id: str,
        plugin: str = "",
        latency_ms: int = 0,
    ) -> "ResultEnvelope":
        return cls.from_tool_result(
            source_type=source_type,
            source_id=source_id,
            tool=tool,
            data=None,
            trace_id=trace_id,
            plugin=plugin,
            latency_ms=latency_ms,
            error=str(exc),
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> "ResultEnvelope":
        """Reconstruct ResultEnvelope from dict, properly handling nested dataclasses."""
        raw_meta = dict(data.get("metadata", {}))
        # node_id is optional; pop it so ResultMetadata(**raw_meta) still works
        # if the dataclass gains new required fields in future.
        node_id = str(raw_meta.pop("node_id", "") or "")
        metadata = ResultMetadata(**raw_meta)
        metadata.node_id = node_id
        provenance = Provenance(**data.get("provenance", {}))
        source_type = SourceType(data.get("source_type", "GENERAL"))
        return cls(
            source_type=source_type,
            source_id=data.get("source_id", ""),
            tool=data.get("tool", ""),
            data=data.get("data"),
            metadata=metadata,
            provenance=provenance,
            error=data.get("error"),
            status=data.get("status", "success"),
        )


@dataclass
class ExecutionContext:
    """Context for tool execution with budget and timeout management."""
    user_id: str
    tenant_id: str
    trace_id: str
    max_concurrent: int = 3
    default_timeout: float = 30.0
    context_budget: Any = None  # ContextBudget instance
    
    # Runtime state
    _semaphore: Any = field(default=None, init=False)
    _start_time: float = field(default_factory=time.monotonic, init=False)
    
    def __post_init__(self):
        import asyncio
        self._semaphore = asyncio.Semaphore(self.max_concurrent)
    
    @property
    def semaphore(self) -> Any:
        return self._semaphore
    
    def check_timeout(self, timeout: float | None = None) -> float:
        """Return remaining time budget."""
        elapsed = time.monotonic() - self._start_time
        limit = timeout or self.default_timeout
        return max(0.1, limit - elapsed)


# Budget constants for t2.small (1GB RAM)
DEFAULT_BUDGETS = {
    SourceType.DOCUMENT: 24000,  # chars
    SourceType.PLUGIN: 8000,     # chars
    SourceType.GENERAL: 4000,    # chars
}

MAX_CONCURRENT_TOOLS = 3
DEFAULT_TOOL_TIMEOUT = 30.0  # seconds