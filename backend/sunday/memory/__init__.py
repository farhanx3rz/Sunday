"""Sunday Memory Subsystem.

Durable, scoped, cloud-authoritative memory with pure-Python ranking,
reciprocal rank fusion, recency decay, and dual-mode entity extraction.
"""

from sunday.memory.extraction import (
    EntityCategory,
    EntityItem,
    ExtractedEntities,
    ExtractedEntity,
    extract_entities_model,
    extract_entities_regex,
)
from sunday.memory.lifecycle import (
    MemoryLifecycleError,
    MemoryLifecycleManager,
    MemoryLifecyclePolicy,
    MemoryProposal,
    MemoryProposalValidationError,
    MemoryProposalValidationResult,
    OptimisticConcurrencyError,
)
from sunday.memory.models import (
    MemoryAccessEvent,
    MemoryEmbedding,
    MemoryItem,
    MemoryRelation,
    MemoryStatus,
    MemoryType,
    Vector,
    VectorType,
)
from sunday.memory.privacy import (
    PrivacyBoundaryError,
    classify_memory_sensitivity,
    detect_sensitive_content,
    filter_memories_for_model,
    get_allowed_sensitivities,
    is_memory_accessible,
    normalize_privacy_level,
    sanitize_memory_text,
    strictest_privacy_level,
    validate_sensitivity_transition,
)
from sunday.memory.ranking import (
    STOPWORDS,
    BM25Scorer,
    bm25_score,
    compute_hybrid_score,
    decay_score,
    exponential_recency_decay,
    reciprocal_rank_fusion,
    tokenize,
)
from sunday.memory.repository import (
    CrossTenantAccessError,
    MemoryNotFoundError,
    MemoryRepositoryError,
    OptimisticLockError,
    SqlMemoryRepository,
)
from sunday.memory.retrieval import (
    HybridRetriever,
    MemoryBundle,
    MemoryProvenance,
    RecalledMemoryItem,
    cosine_similarity,
)

__all__ = [
    # Ranking
    "STOPWORDS",
    "BM25Scorer",
    "bm25_score",
    "compute_hybrid_score",
    "decay_score",
    "exponential_recency_decay",
    "reciprocal_rank_fusion",
    "tokenize",
    # Extraction
    "EntityCategory",
    "EntityItem",
    "ExtractedEntities",
    "ExtractedEntity",
    "extract_entities_model",
    "extract_entities_regex",
    # Models
    "MemoryAccessEvent",
    "MemoryEmbedding",
    "MemoryItem",
    "MemoryRelation",
    "MemoryStatus",
    "MemoryType",
    "Vector",
    "VectorType",
    # Repository
    "SqlMemoryRepository",
    "MemoryRepositoryError",
    "MemoryNotFoundError",
    "OptimisticLockError",
    "CrossTenantAccessError",
    # Retrieval
    "HybridRetriever",
    "MemoryBundle",
    "RecalledMemoryItem",
    "MemoryProvenance",
    "cosine_similarity",
    # Lifecycle
    "MemoryLifecycleManager",
    "MemoryProposal",
    "MemoryProposalValidationResult",
    "MemoryLifecyclePolicy",
    "MemoryLifecycleError",
    "OptimisticConcurrencyError",
    "MemoryProposalValidationError",
    # Privacy
    "get_allowed_sensitivities",
    "filter_memories_for_model",
    "classify_memory_sensitivity",
    "sanitize_memory_text",
    "is_memory_accessible",
    "normalize_privacy_level",
    "strictest_privacy_level",
    "validate_sensitivity_transition",
    "detect_sensitive_content",
    "PrivacyBoundaryError",
]
