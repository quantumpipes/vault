"""Protocol interfaces for qp-vault extensibility.

All pluggable components are defined as Protocols (structural subtyping).
Implement any Protocol to extend qp-vault without inheriting from base classes.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from pathlib import Path

    from qp_vault.models import Chunk, Resource, SearchResult, VaultEvent


@dataclass
class ResourceFilter:
    """Filtering criteria for resource listing."""

    tenant_id: str | None = None
    trust_tier: str | None = None
    data_classification: str | None = None
    resource_type: str | None = None
    status: str | None = None
    lifecycle: str | None = None
    layer: str | None = None
    collection_id: str | None = None
    tags: list[str] | None = None
    limit: int = 50
    offset: int = 0


@dataclass
class ResourceUpdate:
    """Fields that can be updated on a resource."""

    name: str | None = None
    trust_tier: str | None = None
    data_classification: str | None = None
    status: str | None = None
    tags: list[str] | None = None
    metadata: dict[str, Any] | None = None
    lifecycle: str | None = None
    adversarial_status: str | None = None
    valid_from: str | None = None
    valid_until: str | None = None
    supersedes: str | None = None
    superseded_by: str | None = None


@dataclass
class SearchQuery:
    """Search query parameters."""

    query_embedding: list[float] | None = None
    query_text: str = ""
    top_k: int = 10
    threshold: float = 0.0
    vector_weight: float = 0.7
    text_weight: float = 0.3
    filters: ResourceFilter | None = None
    as_of: str | None = None


@dataclass
class ParseResult:
    """Result of parsing a file."""

    text: str = ""
    metadata: dict[str, Any] | None = None
    pages: int = 0


@dataclass
class PolicyResult:
    """Result of a policy evaluation."""

    allowed: bool = True
    reason: str = ""


@runtime_checkable
class StorageBackend(Protocol):
    """Persistence layer for vault resources and chunks."""

    async def initialize(self) -> None:
        """Create tables and indexes."""
        ...

    async def store_resource(self, resource: Resource) -> str:
        """Persist a resource, returning its ID."""
        ...

    async def get_resource(self, resource_id: str) -> Resource | None:
        """Retrieve a resource by ID, or None if not found."""
        ...

    async def get_resources(self, resource_ids: list[str]) -> list[Resource]:
        """Retrieve multiple resources by ID (batch)."""
        ...

    async def list_resources(self, filters: ResourceFilter) -> list[Resource]:
        """List resources matching filter criteria."""
        ...

    async def update_resource(self, resource_id: str, updates: ResourceUpdate) -> Resource:
        """Apply partial updates to a resource."""
        ...

    async def delete_resource(self, resource_id: str, *, hard: bool = False) -> None:
        """Soft-delete (default) or permanently remove a resource."""
        ...

    async def store_chunks(self, resource_id: str, chunks: list[Chunk]) -> None:
        """Store content chunks for a resource."""
        ...

    async def search(self, query: SearchQuery) -> list[SearchResult]:
        """Execute a hybrid search query."""
        ...

    async def get_all_hashes(self) -> list[tuple[str, str]]:
        """Return (resource_id, content_hash) pairs for Merkle verification."""
        ...

    async def get_chunks_for_resource(self, resource_id: str) -> list[Chunk]:
        """Retrieve all chunks belonging to a resource."""
        ...

    async def restore_resource(self, resource_id: str) -> Resource:
        """Restore a soft-deleted resource to indexed status."""
        ...

    async def get_provenance(self, resource_id: str) -> list[dict[str, Any]]:
        """Get provenance records for a resource."""
        ...

    async def store_provenance(
        self,
        provenance_id: str,
        resource_id: str,
        uploader_id: str | None,
        upload_method: str | None,
        source_description: str,
        original_hash: str,
        signature: str | None,
        verified: bool,
        created_at: str,
    ) -> None:
        """Store a content provenance attestation."""
        ...

    async def store_collection(
        self, collection_id: str, name: str, description: str, created_at: str
    ) -> None:
        """Create a new collection."""
        ...

    async def list_collections(self) -> list[dict[str, Any]]:
        """List all collections."""
        ...

    async def count_resources(self, tenant_id: str) -> int:
        """Count non-deleted resources for a tenant (atomic)."""
        ...

    async def find_by_cid(self, cid: str, tenant_id: str | None = None) -> Resource | None:
        """Find an existing resource by content ID (for deduplication)."""
        ...

    async def grep(
        self,
        keywords: list[str],
        filters: ResourceFilter | None = None,
        top_k: int = 60,
    ) -> list[Any]:
        """Multi-keyword text search in a single query.

        Returns raw GrepMatch results (from qp_vault.storage.grep_utils)
        with per-keyword hit flags and native text rank. Scoring
        composition happens in the vault layer.

        Args:
            keywords: Pre-sanitized keyword list.
            filters: Optional resource-level filters.
            top_k: Maximum raw results to return (before vault-layer scoring).

        Returns:
            List of GrepMatch instances from storage.grep_utils.
        """
        ...

    async def get_embedding_dimension(self) -> int | None:
        """Return the embedding dimension of stored vectors, or None if empty."""
        ...


@runtime_checkable
class GraphStorageBackend(Protocol):
    """Storage contract for knowledge graph operations.

    Implementations must handle graph DDL in initialize().
    Uses dict[str, Any] at the storage boundary (same pattern as
    StorageBackend). The GraphEngine service layer converts between
    typed Pydantic models and these dicts.
    """

    # --- Nodes ---
    async def store_node(self, node: dict[str, Any]) -> str: ...
    async def get_node(self, node_id: str) -> dict[str, Any] | None: ...
    async def list_nodes(self, filters: dict[str, Any]) -> tuple[list[dict[str, Any]], int]: ...
    async def search_nodes(
        self, query: str, space_id: str | None, limit: int
    ) -> list[dict[str, Any]]: ...
    async def update_node(self, node_id: str, updates: dict[str, Any]) -> dict[str, Any]: ...
    async def delete_node(self, node_id: str) -> None: ...

    # --- Edges ---
    async def store_edge(self, edge: dict[str, Any]) -> str: ...
    async def get_edges(self, node_id: str, direction: str) -> list[dict[str, Any]]: ...
    async def update_edge(self, edge_id: str, updates: dict[str, Any]) -> dict[str, Any]: ...
    async def delete_edge(self, edge_id: str) -> None: ...

    # --- Traversal ---
    async def neighbors(
        self,
        node_id: str,
        depth: int,
        relation_types: list[str] | None,
        space_id: str | None,
    ) -> list[dict[str, Any]]: ...

    # --- Mentions ---
    async def upsert_mention(
        self,
        node_id: str,
        resource_id: str,
        space_id: str | None,
        context_snippet: str,
    ) -> None: ...
    async def get_backlinks(
        self, node_id: str, limit: int, offset: int
    ) -> list[dict[str, Any]]: ...
    async def get_entities_for_resource(self, resource_id: str) -> list[dict[str, Any]]: ...

    # --- Cross-space ---
    async def add_node_to_space(self, node_id: str, space_id: str) -> None: ...
    async def remove_node_from_space(self, node_id: str, space_id: str) -> None: ...

    # --- Merge ---
    async def merge_nodes(self, keep_id: str, merge_id: str) -> dict[str, Any]: ...

    # --- Scan Jobs ---
    async def store_scan_job(self, job: dict[str, Any]) -> str: ...
    async def get_scan_job(self, job_id: str) -> dict[str, Any] | None: ...
    async def list_scan_jobs(self, filters: dict[str, Any]) -> tuple[list[dict[str, Any]], int]: ...
    async def update_scan_job(self, job_id: str, updates: dict[str, Any]) -> None: ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    """Generates vector embeddings from text."""

    @property
    def dimensions(self) -> int: ...

    @property
    def is_local(self) -> bool:
        """Whether this embedder runs locally (no network calls).

        Used to enforce DataClassification: CONFIDENTIAL/RESTRICTED content
        must not be sent to cloud embedding services.
        """
        return True

    async def embed(self, texts: list[str]) -> list[list[float]]: ...


@runtime_checkable
class AuditProvider(Protocol):
    """Records audit events for vault operations."""

    async def record(self, event: VaultEvent) -> str: ...


@runtime_checkable
class ParserProvider(Protocol):
    """Converts files to text for indexing."""

    @property
    def supported_extensions(self) -> set[str]: ...

    async def parse(self, path: Path) -> ParseResult: ...


@runtime_checkable
class PolicyProvider(Protocol):
    """Evaluates governance policies on vault operations."""

    async def evaluate(
        self, resource: Resource, action: str, context: dict[str, Any]
    ) -> PolicyResult: ...


@dataclass
class ScreeningResult:
    """Result of LLM-based content screening."""

    risk_score: float = 0.0  # 0.0 (safe) to 1.0 (dangerous)
    reasoning: str = ""
    flags: list[str] | None = None  # e.g. ["prompt_injection", "encoded_payload"]


@runtime_checkable
class LLMScreener(Protocol):
    """LLM-based content screening for the Membrane ADAPTIVE_SCAN stage.

    Implementations can use any LLM backend: Anthropic (Claude), OpenAI (GPT),
    Ollama (local/air-gap), or custom. The screener evaluates content for
    adversarial intent that regex patterns cannot catch.
    """

    async def screen(self, content: str) -> ScreeningResult:
        """Evaluate content for adversarial intent.

        Args:
            content: Text content to screen (may be truncated by caller).

        Returns:
            ScreeningResult with risk_score, reasoning, and optional flags.
        """
        ...
