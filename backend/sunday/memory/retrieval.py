"""Multi-stage hybrid memory retrieval pipeline.

Features:
1. Database Query Boundary Scoping: Strict WHERE (account_id, owner_id) compound scoping.
2. Dialect-resilient lexical candidate generation: PostgreSQL FTS / SQLite tokenized matching.
3. Dense semantic vector similarity recall via ModelGateway.embed() + cosine distance.
4. Pure-Python Okapi BM25 + Recency Decay + Importance weighting via ranking.py.
5. Deduplication: Exact normalized content hash + cosine similarity >= 0.95 threshold.
6. Provenance attribution, audit access logging, and typed MemoryBundle assembly.
"""

from __future__ import annotations

from datetime import datetime, timezone
import asyncio
from collections import OrderedDict
import hashlib
import logging
import math
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union
import uuid

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

from pydantic import BaseModel, Field
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from sunday.intelligence.task_classifier import PrivacyLevel
from sunday.memory.extraction import extract_entities_regex
from sunday.memory.models import (
    MemoryAccessEvent,
    MemoryEmbedding,
    MemoryItem,
    MemoryStatus,
    MemoryType,
)
from sunday.memory.privacy import (
    filter_memories_for_model,
    get_allowed_sensitivities,
    normalize_privacy_level,
)
from sunday.memory.ranking import (
    BM25Scorer,
    STOPWORDS,
    compute_hybrid_score,
    exponential_recency_decay,
    tokenize,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Typed Output Contracts
# ---------------------------------------------------------------------------

class MemoryProvenance(BaseModel):
    """Provenance audit metadata for recalled memory."""

    source_type: str = Field(..., description="user_statement, task_result, document, website, system_derived")
    source_id: Optional[str] = Field(default=None, description="Originating task, message, or document ID")
    created_at: datetime = Field(..., description="Timestamp when memory was originally formed")
    confidence: float = Field(default=1.0, ge=0.0, le=1.0, description="Confidence score [0.0, 1.0]")
    account_id: str = Field(..., description="Tenant account boundary ID")
    owner_id: str = Field(..., description="Owner principal boundary ID")


class RecalledMemoryItem(BaseModel):
    """Individually scored and attributed recalled memory item."""

    id: str
    content: str
    memory_type: str
    sensitivity: str
    importance: float
    confidence: float
    score: float = Field(..., description="Composite hybrid relevance score [0.0, 1.0]")
    lexical_score: float = Field(default=0.0, description="Normalized BM25 lexical score")
    vector_score: float = Field(default=0.0, description="Dense cosine similarity score")
    recency_factor: float = Field(default=1.0, description="Exponential recency decay factor [0.0, 1.0]")
    entity_score: float = Field(default=0.0, description="Salient entity overlap score")
    provenance: MemoryProvenance
    created_at: datetime
    updated_at: datetime
    version: int


class MemoryBundle(BaseModel):
    """Structured memory bundle delivered to the Cognitive Core."""

    query: str
    total_recalled: int
    items: List[RecalledMemoryItem] = Field(default_factory=list)
    by_type: Dict[str, List[RecalledMemoryItem]] = Field(default_factory=dict)
    retrieval_metadata: Dict[str, Any] = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Hermetic Vector Math
# ---------------------------------------------------------------------------

def cosine_similarity(v1: Sequence[float], v2: Sequence[float]) -> float:
    """Hermetic cosine similarity computation (NumPy-accelerated with pure-Python fallback).

    Returns value in range [0.0, 1.0]. Clamped to [0.0, 1.0].
    """
    if not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    if np is not None:
        a = np.asarray(v1, dtype=np.float64)
        b = np.asarray(v2, dtype=np.float64)
        norm1 = float(np.linalg.norm(a))
        norm2 = float(np.linalg.norm(b))
        if norm1 == 0.0 or norm2 == 0.0:
            return 0.0
        raw_sim = float(np.dot(a, b) / (norm1 * norm2))
        return max(0.0, min(1.0, raw_sim))
    dot = sum(a * b for a, b in zip(v1, v2))
    norm1 = math.sqrt(sum(a * a for a in v1))
    norm2 = math.sqrt(sum(b * b for b in v2))
    if norm1 == 0.0 or norm2 == 0.0:
        return 0.0
    raw_sim = dot / (norm1 * norm2)
    return max(0.0, min(1.0, raw_sim))


def _cosine_similarity_with_norm(
    v1: Sequence[float],
    norm1: float,
    v2: Sequence[float],
) -> float:
    """Fast cosine similarity reusing a pre-computed norm for v1."""
    if norm1 == 0.0 or not v1 or not v2 or len(v1) != len(v2):
        return 0.0
    if np is not None:
        a = np.asarray(v1, dtype=np.float64)
        b = np.asarray(v2, dtype=np.float64)
        norm2 = float(np.linalg.norm(b))
        if norm2 == 0.0:
            return 0.0
        return max(0.0, min(1.0, float(np.dot(a, b) / (norm1 * norm2))))
    dot = sum(a * b for a, b in zip(v1, v2))
    norm2 = math.sqrt(sum(b * b for b in v2))
    if norm2 == 0.0:
        return 0.0
    return max(0.0, min(1.0, dot / (norm1 * norm2)))


def batch_cosine_similarities(
    query: Sequence[float],
    vectors: Sequence[Sequence[float]],
) -> List[float]:
    """Compute cosine similarities between `query` and all `vectors` in one vectorized pass."""
    if not query or not vectors:
        return [0.0] * len(vectors)
    q_dim = len(query)
    if np is not None:
        q_arr = np.asarray(query, dtype=np.float64)
        q_norm = float(np.linalg.norm(q_arr))
        if q_norm == 0.0:
            return [0.0] * len(vectors)
        valid_indices = [i for i, v in enumerate(vectors) if v and len(v) == q_dim]
        if not valid_indices:
            return [0.0] * len(vectors)
        mat = np.asarray([vectors[i] for i in valid_indices], dtype=np.float64)
        row_norms = np.linalg.norm(mat, axis=1)
        denom = row_norms * q_norm
        sims = np.where(denom > 0.0, (mat @ q_arr) / np.where(denom > 0.0, denom, 1.0), 0.0)
        sims = np.clip(sims, 0.0, 1.0)
        out = [0.0] * len(vectors)
        for idx, val in zip(valid_indices, sims.tolist()):
            out[idx] = float(val)
        return out
    q_norm = math.sqrt(sum(a * a for a in query))
    return [_cosine_similarity_with_norm(query, q_norm, v) for v in vectors]


# ---------------------------------------------------------------------------
# Hybrid Retriever Engine
# ---------------------------------------------------------------------------

class HybridRetriever:
    """Production hybrid retrieval pipeline executing the 6-stage memory recall cycle."""

    DEFAULT_WEIGHTS = {
        "vector": 0.40,
        "lexical": 0.25,
        "entity": 0.15,
        "recency": 0.10,
        "importance": 0.10,
    }

    def __init__(
        self,
        model_gateway: Optional[Any] = None,
        weights: Optional[Dict[str, float]] = None,
        recency_half_life_days: float = 30.0,
        dedup_cosine_threshold: float = 0.95,
        candidate_pool_limit: int = 120,
        embedding_cache_max_entries: int = 256,
        embedding_cache_ttl_seconds: float = 60.0,
    ) -> None:
        self.model_gateway = model_gateway
        self.weights = dict(weights if weights is not None else self.DEFAULT_WEIGHTS)
        self.recency_half_life_days = recency_half_life_days
        self.dedup_cosine_threshold = dedup_cosine_threshold
        self.candidate_pool_limit = candidate_pool_limit
        # Query-vector caching is deliberately scoped to embeddings only.  It
        # never caches recalled memories, authorization decisions, or tenant
        # data, so database privacy filtering and lifecycle updates still run
        # on every retrieval.
        self.embedding_cache_max_entries = max(0, embedding_cache_max_entries)
        self.embedding_cache_ttl_seconds = max(0.0, embedding_cache_ttl_seconds)
        self._embedding_cache: OrderedDict[Tuple[str, str], Tuple[float, List[float]]] = OrderedDict()
        self._embedding_inflight: Dict[Tuple[str, str], asyncio.Task[List[float]]] = {}
        self._embedding_cache_lock = asyncio.Lock()

    async def _get_query_embedding(
        self,
        query: str,
        embedding_model: Optional[str],
    ) -> Optional[List[float]]:
        """Embed via ModelGateway with bounded TTL cache and single-flight coalescing.

        Concurrent requests for the same model/query share one gateway call.
        Failures are never cached, and callers receive copies so no invocation
        can mutate a cached vector used by another request.
        """
        if self.model_gateway is None:
            return None

        key = (embedding_model or "__gateway_default__", query.strip())
        if not key[1]:
            return None
        now_monotonic = asyncio.get_running_loop().time()

        if self.embedding_cache_max_entries == 0 or self.embedding_cache_ttl_seconds == 0:
            embeddings = await self.model_gateway.embed([query], model=embedding_model)
            return list(embeddings[0]) if embeddings else None

        async with self._embedding_cache_lock:
            cached = self._embedding_cache.get(key)
            if cached is not None:
                stored_at, vector = cached
                if now_monotonic - stored_at <= self.embedding_cache_ttl_seconds:
                    self._embedding_cache.move_to_end(key)
                    return list(vector)
                del self._embedding_cache[key]

            future = self._embedding_inflight.get(key)
            if future is None:
                async def _embed() -> List[float]:
                    embeddings = await self.model_gateway.embed([query], model=embedding_model)
                    return list(embeddings[0]) if embeddings else []

                future = asyncio.create_task(_embed())
                self._embedding_inflight[key] = future

                def _evict_done(done_fut: asyncio.Future[Any]) -> None:
                    if self._embedding_inflight.get(key) is done_fut:
                        self._embedding_inflight.pop(key, None)

                future.add_done_callback(_evict_done)

        try:
            vector = await asyncio.shield(future)
        except BaseException:
            async with self._embedding_cache_lock:
                if self._embedding_inflight.get(key) is future:
                    self._embedding_inflight.pop(key, None)
            raise

        async with self._embedding_cache_lock:
            if self._embedding_inflight.get(key) is future:
                self._embedding_inflight.pop(key, None)
            if vector:
                self._embedding_cache[key] = (asyncio.get_running_loop().time(), list(vector))
                self._embedding_cache.move_to_end(key)
                while len(self._embedding_cache) > self.embedding_cache_max_entries:
                    self._embedding_cache.popitem(last=False)
        return list(vector) if vector else None

    async def retrieve(
        self,
        session_or_repo: Any,
        account_id: Union[uuid.UUID, str],
        owner_id: Union[uuid.UUID, str],
        query: str,
        task_privacy: Union[PrivacyLevel, str] = PrivacyLevel.INTERNAL,
        is_online_model: bool = False,
        limit: int = 10,
        memory_types: Optional[List[str]] = None,
        embedding_model: Optional[str] = None,
        task_id: Optional[Union[uuid.UUID, str]] = None,
        record_access_events: bool = True,
        min_relevance: float = 0.0,
    ) -> MemoryBundle:
        """Execute multi-stage hybrid retrieval across the 6 pipeline stages."""
        # Resolve session
        if hasattr(session_or_repo, "_session") and session_or_repo._session is not None:
            session: AsyncSession = session_or_repo._session
        elif hasattr(session_or_repo, "session") and session_or_repo.session is not None:
            session = session_or_repo.session
        else:
            session = session_or_repo

        account_str = str(account_id)
        owner_str = str(owner_id)
        now = datetime.now(timezone.utc)
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)

        # STAGE 1: Scoped Pre-Filtering at Database Query Boundary
        allowed_sensitivities = get_allowed_sensitivities(
            task_privacy=task_privacy,
            is_online_model=is_online_model,
        )

        base_stmt = select(MemoryItem).where(
            MemoryItem.account_id == account_str,
            MemoryItem.owner_id == owner_str,
            MemoryItem.status == MemoryStatus.ACTIVE.value,
            MemoryItem.sensitivity.in_(allowed_sensitivities),
            or_(
                MemoryItem.expires_at.is_(None),
                MemoryItem.expires_at > now_naive,
            ),
        )

        if memory_types:
            base_stmt = base_stmt.where(MemoryItem.memory_type.in_(memory_types))

        # STAGE 2: Lexical Candidate Generation (strip workspace-path boilerplate so path segments don't crowd search_terms[:10])
        clean_query = re.sub(
            r"(?im)^\s*(?:working\s+directory|workspace(?:\s+directory)?)\s*:[^\r\n]*\r?\n?",
            "",
            query or "",
        ).strip() or query
        query_tokens = [t for t in tokenize(clean_query, filter_stopwords=True) if len(t) > 1 or t.isdigit()]
        query_entities = extract_entities_regex(clean_query)
        search_terms = list(dict.fromkeys(query_tokens + [e.lower() for e in query_entities if len(e.strip()) > 1]))

        candidate_stmt = base_stmt
        if search_terms:
            lexical_conditions = [
                or_(
                    MemoryItem.content.ilike(f"%{term}%"),
                    MemoryItem.normalized_content.ilike(f"%{term}%"),
                )
                for term in search_terms[:10]
            ]
            candidate_stmt = candidate_stmt.where(or_(*lexical_conditions))

        candidate_stmt = candidate_stmt.order_by(MemoryItem.importance.desc(), MemoryItem.updated_at.desc()).limit(self.candidate_pool_limit)
        res = await session.execute(candidate_stmt)
        candidates: List[MemoryItem] = list(res.scalars().all())

        # If lexical search yielded fewer candidates than limit (or we have an embedder for semantic recall),
        # pull recent/important active memories up to candidate_pool_limit to prevent recall starvation.
        if len(candidates) < limit or (self.model_gateway is not None and len(candidates) < self.candidate_pool_limit):
            fallback_stmt = base_stmt.order_by(MemoryItem.updated_at.desc(), MemoryItem.importance.desc()).limit(self.candidate_pool_limit)
            fallback_res = await session.execute(fallback_stmt)
            existing_ids = {c.id for c in candidates}
            for extra in fallback_res.scalars().all():
                if extra.id not in existing_ids:
                    candidates.append(extra)
                    existing_ids.add(extra.id)
                    if len(candidates) >= self.candidate_pool_limit:
                        break

        if not candidates:
            return MemoryBundle(
                query=query,
                total_recalled=0,
                items=[],
                by_type={},
                retrieval_metadata={"candidate_count": 0, "status": "empty"},
            )

        # STAGE 3: Dense Semantic Vector Generation
        query_embedding: Optional[List[float]] = None
        if self.model_gateway is not None:
            try:
                query_embedding = await self._get_query_embedding(clean_query, embedding_model)
            except Exception as exc:
                logger.warning("ModelGateway embedding failed; falling back to lexical scoring: %s", exc)
                query_embedding = None

        # Apply model and dimensionality filters in SQL before any vectors enter
        # Python scoring. This prevents cross-model/cross-dimension comparison.
        candidate_ids = [c.id for c in candidates]
        emb_stmt = select(MemoryEmbedding).where(MemoryEmbedding.memory_id.in_(candidate_ids))
        if query_embedding is not None:
            emb_stmt = emb_stmt.where(MemoryEmbedding.dimension == len(query_embedding))
        if embedding_model is not None:
            emb_stmt = emb_stmt.where(MemoryEmbedding.embedding_model == embedding_model)
        emb_res = await session.execute(emb_stmt)
        embeddings_by_memory_id: Dict[str, MemoryEmbedding] = {
            emb.memory_id: emb for emb in emb_res.scalars().all()
        }

        # Build BM25 index over candidate corpus
        corpus_texts = [c.content for c in candidates]
        bm25_scorer = BM25Scorer(corpus_texts)
        raw_bm25_scores = bm25_scorer.score_all(clean_query)

        # STAGE 4: Hybrid Multi-Factor Scoring
        scored_candidates: List[Tuple[MemoryItem, float, float, float, float, float, Optional[List[float]]]] = []
        non_stop_query_tokens = {t for t in tokenize(clean_query, filter_stopwords=True) if len(t) > 1 or t.isdigit()}
        query_entity_set = set(e.lower() for e in query_entities)
        query_norm = math.sqrt(sum(a * a for a in query_embedding)) if query_embedding is not None else 0.0
        doc_tokens_by_id: Dict[str, List[str]] = {}

        # Batch-compute vector similarities in one vectorized NumPy pass when available
        batch_vec_scores: Dict[str, float] = {}
        if query_embedding is not None and query_norm > 0.0 and embeddings_by_memory_id:
            q_dim = len(query_embedding)
            vec_ids: List[str] = []
            vec_rows: List[Sequence[float]] = []
            for item in candidates:
                emb_rec = embeddings_by_memory_id.get(item.id)
                if emb_rec is not None and emb_rec.embedding is not None and len(emb_rec.embedding) == q_dim:
                    vec_ids.append(item.id)
                    vec_rows.append(emb_rec.embedding)
            if vec_rows:
                for vid, sim_val in zip(vec_ids, batch_cosine_similarities(query_embedding, vec_rows)):
                    batch_vec_scores[vid] = sim_val

        for idx, item in enumerate(candidates):
            # 1. Lexical score (hyperbolic saturation to [0.0, 1.0])
            raw_bm25 = raw_bm25_scores[idx] if idx < len(raw_bm25_scores) else 0.0
            lexical_score = raw_bm25 / (raw_bm25 + 1.0) if raw_bm25 > 0.0 else 0.0

            # 2. Vector score (reuses batch NumPy pass or pre-computed query_norm)
            emb_record = embeddings_by_memory_id.get(item.id)
            item_vector = emb_record.embedding if emb_record is not None else None
            if item.id in batch_vec_scores:
                vector_score = batch_vec_scores[item.id]
            elif query_embedding is not None and item_vector is not None:
                vector_score = _cosine_similarity_with_norm(query_embedding, query_norm, item_vector)
            else:
                vector_score = 0.0

            # 3. Recency decay factor
            created_at = item.created_at
            if created_at.tzinfo is None:
                created_at = created_at.replace(tzinfo=timezone.utc)
            recency_factor = exponential_recency_decay(
                created_at=created_at,
                half_life_days=self.recency_half_life_days,
                reference_time=now,
            )

            # 4. Importance
            importance = float(item.importance)

            # 5. Entity overlap score (skip expensive 10-regex scan when query has no entities)
            entity_score = 0.0
            if query_entity_set:
                item_entities = set(e.lower() for e in extract_entities_regex(item.content))
                overlap = len(item_entities.intersection(query_entity_set))
                entity_score = min(1.0, overlap / float(len(query_entity_set)))

            # Tokenize each candidate once and share between relevance gating and deduplication
            full_doc_tokens = tokenize(item.content)
            doc_tokens_by_id[item.id] = full_doc_tokens

            # Relevance gate (decoupled from recency/importance so unrelated queries stay clean)
            if min_relevance > 0.0:
                non_stop_doc_tokens = {
                    t for t in full_doc_tokens if t not in STOPWORDS and (len(t) > 1 or t.isdigit())
                }
                token_overlap = non_stop_query_tokens.intersection(non_stop_doc_tokens)
                has_term_match = bool(token_overlap) or entity_score > 0.0
                if has_term_match:
                    overlap_ratio = (
                        len(token_overlap) / float(len(non_stop_query_tokens))
                        if non_stop_query_tokens
                        else 0.0
                    )
                    query_relevance = max(lexical_score, vector_score, entity_score, overlap_ratio)
                    if query_relevance < min_relevance:
                        continue
                else:
                    if query_embedding is not None and item_vector is not None:
                        if vector_score < max(min_relevance, 0.54):
                            continue
                    else:
                        continue

            # Composite hybrid score
            composite_score = compute_hybrid_score(
                lexical_score=lexical_score,
                vector_score=vector_score,
                recency_factor=recency_factor,
                importance=importance,
                entity_score=entity_score,
                weights=self.weights,
            )

            scored_candidates.append(
                (item, composite_score, lexical_score, vector_score, recency_factor, entity_score, item_vector)
            )

        # Sort candidates descending by composite score
        scored_candidates.sort(key=lambda x: -x[1])

        # STAGE 5: Deduplication (Content Hash & Cosine Similarity >= 0.95)
        selected_records: List[Tuple[MemoryItem, float, float, float, float, float]] = []
        selected_vectors: List[List[float]] = []
        selected_unit_vecs: List[Any] = []
        seen_content_hashes: Set[str] = set()

        for item, comp_score, lex_score, vec_score, rec_factor, ent_score, item_vec in scored_candidates:
            # 1. Exact / normalized content hash dedup (reusing cached tokens)
            normalized_tokens = doc_tokens_by_id.get(item.id) or tokenize(item.content)
            normalized_text = " ".join(normalized_tokens) if normalized_tokens else item.content.strip().lower()
            content_hash = hashlib.sha256(normalized_text.encode("utf-8")).hexdigest()
            if content_hash in seen_content_hashes:
                continue

            # 2. Vector near-duplicate dedup (cosine >= 0.95)
            is_near_duplicate = False
            unit_vec: Any = None
            if item_vec is not None:
                if np is not None:
                    v_arr = np.asarray(item_vec, dtype=np.float64)
                    v_norm = float(np.linalg.norm(v_arr))
                    if v_norm > 0.0:
                        unit_vec = v_arr / v_norm
                        if selected_unit_vecs:
                            same_dim = [sv for sv in selected_unit_vecs if sv.shape == unit_vec.shape]
                            if same_dim:
                                max_sim = float(np.max(np.vstack(same_dim) @ unit_vec))
                                if max_sim >= self.dedup_cosine_threshold:
                                    is_near_duplicate = True
                else:
                    for existing_vec in selected_vectors:
                        if cosine_similarity(item_vec, existing_vec) >= self.dedup_cosine_threshold:
                            is_near_duplicate = True
                            break

            if is_near_duplicate:
                continue

            # Retain unique candidate
            seen_content_hashes.add(content_hash)
            if item_vec is not None:
                if unit_vec is not None:
                    selected_unit_vecs.append(unit_vec)
                else:
                    selected_vectors.append(item_vec)
            selected_records.append((item, comp_score, lex_score, vec_score, rec_factor, ent_score))

            if len(selected_records) >= limit:
                break

        # STAGE 6: Provenance Attribution and Output Packaging
        recalled_items: List[RecalledMemoryItem] = []
        by_type: Dict[str, List[RecalledMemoryItem]] = {}

        for item, comp_score, lex_score, vec_score, rec_factor, ent_score in selected_records:
            provenance = MemoryProvenance(
                source_type=item.source_type,
                source_id=item.source_id,
                created_at=item.created_at,
                confidence=float(item.confidence),
                account_id=item.account_id,
                owner_id=item.owner_id,
            )
            recalled_item = RecalledMemoryItem(
                id=item.id,
                content=item.content,
                memory_type=item.memory_type,
                sensitivity=item.sensitivity,
                importance=float(item.importance),
                confidence=float(item.confidence),
                score=round(comp_score, 4),
                lexical_score=round(lex_score, 4),
                vector_score=round(vec_score, 4),
                recency_factor=round(rec_factor, 4),
                entity_score=round(ent_score, 4),
                provenance=provenance,
                created_at=item.created_at,
                updated_at=item.updated_at,
                version=item.version,
            )
            recalled_items.append(recalled_item)
            by_type.setdefault(item.memory_type, []).append(recalled_item)

            # Record audit access event
            if record_access_events:
                event = MemoryAccessEvent(
                    memory_id=item.id,
                    task_id=str(task_id) if task_id else None,
                    access_purpose="retrieval",
                )
                session.add(event)

        if record_access_events and recalled_items:
            await session.flush()

        return MemoryBundle(
            query=query,
            total_recalled=len(recalled_items),
            items=recalled_items,
            by_type=by_type,
            retrieval_metadata={
                "candidate_pool_size": len(candidates),
                "weights_used": self.weights,
                "recency_half_life_days": self.recency_half_life_days,
                "dedup_cosine_threshold": self.dedup_cosine_threshold,
                "embedding_model": embedding_model,
                "embedding_dimension": len(query_embedding) if query_embedding is not None else None,
                "min_relevance": min_relevance,
            },
        )
