"""SQLAlchemy-backed scoped repository for the Sunday Durable Memory Subsystem.

Enforces strict tenant/principal isolation (account_id, owner_id) at every SQL query boundary.
Dual-engine compatibility: PostgreSQL + pgvector primary engine with seamless
fallback for in-memory SQLite test sessions.
"""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timezone
import math
from typing import Any, AsyncGenerator, Dict, List, Optional, Sequence, Tuple, Union
from uuid import UUID

from sqlalchemy import cast, delete, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from sqlalchemy.orm import selectinload

from sunday.memory.models import (
    PGVECTOR_AVAILABLE,
    MemoryAccessEvent,
    MemoryEmbedding,
    MemoryItem,
    MemoryRelation,
    MemoryStatus,
    MemoryType,
    VectorType,
)
from sunday.memory.privacy import validate_sensitivity_transition


class MemoryRepositoryError(Exception):
    """Base exception for memory repository operations."""


class MemoryNotFoundError(MemoryRepositoryError):
    """Raised when a requested memory item is not found within the tenant scope."""


class OptimisticLockError(MemoryRepositoryError):
    """Raised when an update fails due to a version conflict."""


class CrossTenantAccessError(MemoryRepositoryError):
    """Raised when attempting to access or link memories across tenant boundaries."""


def _to_uuid_str(val: Union[UUID, str]) -> str:
    """Coerce UUID or string to canonical UUID string."""
    return str(val) if isinstance(val, (UUID, str)) else str(val)


def _cosine_similarity(a: Sequence[float], b: Sequence[float]) -> float:
    """Pure-Python cosine similarity between two vectors."""
    if not a or not b or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    raw = dot / (norm_a * norm_b)
    return max(0.0, min(1.0, raw))


class SqlMemoryRepository:
    """SQLAlchemy repository for the Sunday Durable Memory Subsystem.

    Every SQL query enforces WHERE account_id = :account_id AND owner_id = :owner_id.
    Global fetches followed by in-memory filtering are strictly prohibited.
    """

    def __init__(
        self,
        session_or_factory: Union[async_sessionmaker[AsyncSession], AsyncSession],
    ) -> None:
        if isinstance(session_or_factory, async_sessionmaker):
            self._factory: Optional[async_sessionmaker[AsyncSession]] = session_or_factory
            self._session: Optional[AsyncSession] = None
        else:
            self._factory = None
            self._session = session_or_factory

    @property
    def session(self) -> Optional[AsyncSession]:
        """Accessor for direct session if initialized with one."""
        return self._session

    @asynccontextmanager
    async def _get_session(self) -> AsyncGenerator[AsyncSession, None]:
        """Context manager providing an active session."""
        if self._session is not None:
            yield self._session
            await self._session.flush()
        else:
            assert self._factory is not None
            async with self._factory() as session:
                async with session.begin():
                    yield session

    # ---------------------------------------------------------------------------
    # CRUD & Batch Operations
    # ---------------------------------------------------------------------------

    async def store(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_type: Union[MemoryType, str],
        content: str,
        *,
        normalized_content: Optional[str] = None,
        confidence: float = 1.0,
        importance: float = 0.5,
        sensitivity: str = "internal",
        source_type: str = "task_result",
        source_id: Optional[str] = None,
        expires_at: Optional[datetime] = None,
        embedding: Optional[Sequence[float]] = None,
        embedding_model: Optional[str] = None,
        relations: Optional[Sequence[Dict[str, Any]]] = None,
    ) -> MemoryItem:
        """Store a new memory item within the specified tenant boundary."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        mtype_str = str(getattr(memory_type, "value", memory_type))

        async with self._get_session() as session:
            item = MemoryItem(
                account_id=acc_str,
                owner_id=own_str,
                memory_type=mtype_str,
                content=content,
                normalized_content=normalized_content,
                confidence=confidence,
                importance=importance,
                sensitivity=sensitivity,
                source_type=source_type,
                source_id=source_id,
                version=1,
                status=MemoryStatus.ACTIVE.value,
                expires_at=expires_at,
            )
            session.add(item)
            await session.flush()

            if embedding is not None:
                emb_record = MemoryEmbedding(
                    memory_id=item.id,
                    embedding_model=embedding_model or "nomic-embed-text",
                    dimension=len(embedding),
                    embedding=list(embedding),
                )
                session.add(emb_record)

            if relations:
                for rel in relations:
                    target_id = _to_uuid_str(rel["target_memory_id"])
                    # Verify target exists in same scope
                    tgt_exists = await session.scalar(
                        select(MemoryItem.id).where(
                            MemoryItem.id == target_id,
                            MemoryItem.account_id == acc_str,
                            MemoryItem.owner_id == own_str,
                        )
                    )
                    if not tgt_exists:
                        raise CrossTenantAccessError(
                            f"Target memory {target_id} not found in scope for relation"
                        )
                    rel_record = MemoryRelation(
                        source_memory_id=item.id,
                        relation_type=rel["relation_type"],
                        target_memory_id=target_id,
                        confidence=rel.get("confidence", 1.0),
                    )
                    session.add(rel_record)

            await session.flush()
            return item

    async def add_embedding(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        embedding: Sequence[float],
        *,
        embedding_model: str = "nomic-embed-text",
    ) -> Optional[MemoryEmbedding]:
        """Insert or update a vector embedding for an owned MemoryItem."""
        if not embedding:
            return None
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        mem_str = _to_uuid_str(memory_id)
        vec = [float(x) for x in embedding]
        dim = len(vec)

        async with self._get_session() as session:
            owned_id = await session.scalar(
                select(MemoryItem.id).where(
                    MemoryItem.id == mem_str,
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                )
            )
            if owned_id is None:
                return None

            existing = (
                await session.execute(
                    select(MemoryEmbedding).where(
                        MemoryEmbedding.memory_id == mem_str,
                        MemoryEmbedding.embedding_model == embedding_model,
                        MemoryEmbedding.dimension == dim,
                    )
                )
            ).scalar_one_or_none()
            if existing is not None:
                existing.embedding = vec
                await session.flush()
                return existing

            emb_record = MemoryEmbedding(
                memory_id=mem_str,
                embedding_model=embedding_model,
                dimension=dim,
                embedding=vec,
            )
            session.add(emb_record)
            await session.flush()
            return emb_record

    async def batch_store(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        items_data: Sequence[Dict[str, Any]],
    ) -> List[MemoryItem]:
        """Store multiple memory items atomically within the tenant boundary."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        stored_items: List[MemoryItem] = []

        async with self._get_session() as session:
            for data in items_data:
                mtype = str(getattr(data["memory_type"], "value", data["memory_type"]))
                item = MemoryItem(
                    account_id=acc_str,
                    owner_id=own_str,
                    memory_type=mtype,
                    content=data["content"],
                    normalized_content=data.get("normalized_content"),
                    confidence=data.get("confidence", 1.0),
                    importance=data.get("importance", 0.5),
                    sensitivity=data.get("sensitivity", "internal"),
                    source_type=data.get("source_type", "task_result"),
                    source_id=data.get("source_id"),
                    version=1,
                    status=MemoryStatus.ACTIVE.value,
                    expires_at=data.get("expires_at"),
                )
                session.add(item)
                await session.flush()

                if "embedding" in data and data["embedding"] is not None:
                    emb = list(data["embedding"])
                    emb_rec = MemoryEmbedding(
                        memory_id=item.id,
                        embedding_model=data.get("embedding_model", "nomic-embed-text"),
                        dimension=len(emb),
                        embedding=emb,
                    )
                    session.add(emb_rec)

                stored_items.append(item)

            await session.flush()
            return stored_items

    async def get_by_id(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        *,
        include_embeddings: bool = False,
        include_relations: bool = False,
        access_purpose: Optional[str] = None,
        task_id: Optional[Union[UUID, str]] = None,
    ) -> Optional[MemoryItem]:
        """Retrieve a memory item by ID, scoped strictly by account_id and owner_id."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        mid_str = _to_uuid_str(memory_id)

        async with self._get_session() as session:
            stmt = select(MemoryItem).where(
                MemoryItem.id == mid_str,
                MemoryItem.account_id == acc_str,
                MemoryItem.owner_id == own_str,
            )
            if include_embeddings:
                stmt = stmt.options(selectinload(MemoryItem.embeddings))
            if include_relations:
                stmt = stmt.options(
                    selectinload(MemoryItem.outgoing_relations),
                    selectinload(MemoryItem.incoming_relations),
                )

            res = await session.execute(stmt)
            item = res.scalars().first()

            if item is not None and access_purpose:
                event = MemoryAccessEvent(
                    memory_id=item.id,
                    task_id=_to_uuid_str(task_id) if task_id else None,
                    access_purpose=access_purpose,
                )
                session.add(event)
                await session.flush()

            return item

    async def list_by_scope(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        *,
        memory_type: Optional[Union[MemoryType, str]] = None,
        status: Optional[Union[MemoryStatus, str]] = MemoryStatus.ACTIVE.value,
        min_confidence: Optional[float] = None,
        min_importance: Optional[float] = None,
        sensitivities: Optional[Sequence[str]] = None,
        include_expired: bool = False,
        limit: int = 100,
        offset: int = 0,
        order_by: str = "created_at_desc",
    ) -> List[MemoryItem]:
        """List memory items scoped strictly by account_id and owner_id."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)

        conditions = [
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
        ]

        if memory_type is not None:
            conditions.append(
                MemoryItem.memory_type == str(getattr(memory_type, "value", memory_type))
            )
        if status is not None:
            conditions.append(
                MemoryItem.status == str(getattr(status, "value", status))
            )
        if min_confidence is not None:
            conditions.append(MemoryItem.confidence >= min_confidence)
        if min_importance is not None:
            conditions.append(MemoryItem.importance >= min_importance)
        if sensitivities is not None:
            conditions.append(MemoryItem.sensitivity.in_(sensitivities))
        if not include_expired:
            now = datetime.now(timezone.utc).replace(tzinfo=None)
            conditions.append(
                or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now)
            )

        stmt = select(MemoryItem).where(*conditions)

        if order_by == "created_at_desc":
            stmt = stmt.order_by(MemoryItem.created_at.desc())
        elif order_by == "created_at_asc":
            stmt = stmt.order_by(MemoryItem.created_at.asc())
        elif order_by == "importance_desc":
            stmt = stmt.order_by(MemoryItem.importance.desc())
        elif order_by == "confidence_desc":
            stmt = stmt.order_by(MemoryItem.confidence.desc())

        effective_limit = max(1, min(limit, 100))
        stmt = stmt.offset(offset).limit(effective_limit)

        async with self._get_session() as session:
            res = await session.execute(stmt)
            return list(res.scalars().all())

    list_active = list_by_scope

    async def update(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        updates: Optional[Union[Dict[str, Any], str]] = None,
        expected_version: Optional[int] = None,
        *,
        content: Optional[str] = None,
        **kwargs: Any,
    ) -> MemoryItem:
        """Update a memory item with atomic optimistic concurrency control."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        mid_str = _to_uuid_str(memory_id)

        if updates is None:
            update_dict: Dict[str, Any] = {}
        elif isinstance(updates, str):
            update_dict = {"content": updates}
        else:
            update_dict = dict(updates)

        if content is not None:
            update_dict["content"] = content
        update_dict.update(kwargs)

        _non_nullable_cols = {"memory_type", "content", "confidence", "importance", "sensitivity", "status"}
        vals = {
            k: v for k, v in update_dict.items()
            if not (k in _non_nullable_cols and v is None)
        }
        vals["updated_at"] = datetime.now(timezone.utc).replace(tzinfo=None)

        async with self._get_session() as session:
            if "sensitivity" in update_dict and update_dict["sensitivity"] is not None:
                current_sens = await session.scalar(
                    select(MemoryItem.sensitivity).where(
                        MemoryItem.id == mid_str,
                        MemoryItem.account_id == acc_str,
                        MemoryItem.owner_id == own_str,
                    )
                )
                if current_sens is None:
                    raise MemoryNotFoundError(
                        f"Memory item {mid_str} not found in scope ({acc_str}, {own_str})"
                    )
                validate_sensitivity_transition(current_sens, update_dict["sensitivity"])

            where_conditions = [
                MemoryItem.id == mid_str,
                MemoryItem.account_id == acc_str,
                MemoryItem.owner_id == own_str,
                MemoryItem.status != MemoryStatus.DELETED.value,
            ]

            if expected_version is not None:
                where_conditions.append(MemoryItem.version == expected_version)
                vals["version"] = expected_version + 1
            else:
                vals["version"] = MemoryItem.version + 1

            stmt = update(MemoryItem).where(*where_conditions).values(**vals)
            result = await session.execute(stmt)

            if result.rowcount == 0:
                # Distinguish missing/deleted item vs OCC mismatch
                existing_ver = await session.scalar(
                    select(MemoryItem.version).where(
                        MemoryItem.id == mid_str,
                        MemoryItem.account_id == acc_str,
                        MemoryItem.owner_id == own_str,
                        MemoryItem.status != MemoryStatus.DELETED.value,
                    )
                )
                if existing_ver is not None and expected_version is not None:
                    raise OptimisticLockError(
                        f"OCC conflict on memory {mid_str}: current version {existing_ver}, "
                        f"expected {expected_version}"
                    )
                raise MemoryNotFoundError(
                    f"Memory item {mid_str} not found in scope ({acc_str}, {own_str})"
                )

            # Retrieve updated item
            get_stmt = select(MemoryItem).where(
                MemoryItem.id == mid_str,
                MemoryItem.account_id == acc_str,
                MemoryItem.owner_id == own_str,
            )
            item = (await session.execute(get_stmt)).scalars().one()
            return item

    async def delete(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        *,
        soft: bool = True,
    ) -> bool:
        """Delete a single memory item (soft or hard) within the tenant boundary."""
        deleted_count = await self.batch_delete(
            account_id, owner_id, [memory_id], soft=soft
        )
        return deleted_count > 0

    async def retrieve(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        query: str,
        task_privacy: Union[str, Any] = "internal",
        limit: int = 10,
        memory_types: Optional[List[str]] = None,
        is_online_model: bool = False,
    ) -> List[Any]:
        """Scoped hybrid retrieval enforcing SQL query boundary isolation and privacy filtering."""
        from sunday.memory.retrieval import HybridRetriever
        retriever = HybridRetriever()
        async with self._get_session() as session:
            bundle = await retriever.retrieve(
                session_or_repo=session,
                account_id=account_id,
                owner_id=owner_id,
                query=query,
                task_privacy=task_privacy,
                is_online_model=is_online_model,
                limit=limit,
                memory_types=memory_types,
            )
            return bundle.items

    async def batch_delete(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_ids: Sequence[Union[UUID, str]],
        *,
        soft: bool = True,
    ) -> int:
        """Batch delete memory items (soft or hard) within the tenant boundary."""
        if not memory_ids:
            return 0

        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        target_ids = [_to_uuid_str(mid) for mid in memory_ids]

        async with self._get_session() as session:
            if soft:
                now = datetime.now(timezone.utc).replace(tzinfo=None)
                stmt = (
                    update(MemoryItem)
                    .where(
                        MemoryItem.id.in_(target_ids),
                        MemoryItem.account_id == acc_str,
                        MemoryItem.owner_id == own_str,
                        MemoryItem.status != MemoryStatus.DELETED.value,
                    )
                    .values(
                        status=MemoryStatus.DELETED.value,
                        version=MemoryItem.version + 1,
                        updated_at=now,
                    )
                )
            else:
                stmt = delete(MemoryItem).where(
                    MemoryItem.id.in_(target_ids),
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                )

            result = await session.execute(stmt)
            return result.rowcount

    async def purge_expired(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        *,
        reference_time: Optional[datetime] = None,
        soft: bool = True,
    ) -> int:
        """Purge or mark expired memories within the tenant boundary."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        if reference_time is not None:
            now = reference_time.astimezone(timezone.utc).replace(tzinfo=None) if reference_time.tzinfo is not None else reference_time
        else:
            now = datetime.now(timezone.utc).replace(tzinfo=None)

        async with self._get_session() as session:
            where_conditions = [
                MemoryItem.account_id == acc_str,
                MemoryItem.owner_id == own_str,
                MemoryItem.expires_at.is_not(None),
                MemoryItem.expires_at <= now,
            ]
            if soft:
                where_conditions.append(MemoryItem.status == MemoryStatus.ACTIVE.value)
                stmt = (
                    update(MemoryItem)
                    .where(*where_conditions)
                    .values(
                        status=MemoryStatus.DELETED.value,
                        version=MemoryItem.version + 1,
                        updated_at=now,
                    )
                )
            else:
                stmt = delete(MemoryItem).where(*where_conditions)

            result = await session.execute(stmt)
            return result.rowcount

    # ---------------------------------------------------------------------------
    # Dual-Engine Candidate Retrieval (Vector & Lexical)
    # ---------------------------------------------------------------------------

    async def vector_search_candidates(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        query_vector: Sequence[float],
        *,
        memory_type: Optional[Union[MemoryType, str]] = None,
        embedding_model: Optional[str] = None,
        limit: int = 20,
        min_similarity: float = 0.0,
    ) -> List[Tuple[MemoryItem, float]]:
        """Dense semantic vector similarity candidate retrieval (PostgreSQL/SQLite dual-engine)."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        now = datetime.now(timezone.utc).replace(tzinfo=None)
        query_dimension = len(query_vector)
        if query_dimension == 0:
            return []

        async with self._get_session() as session:
            dialect_name = getattr(session.bind, "dialect", None)
            name = dialect_name.name if dialect_name else ""

            if name == "postgresql" and PGVECTOR_AVAILABLE:
                vec_str = f"[{','.join(str(float(x)) for x in query_vector)}]"
                dist_op = MemoryEmbedding.embedding.op("<=>")(cast(vec_str, VectorType()))
                stmt = (
                    select(MemoryItem, dist_op.label("distance"))
                    .join(MemoryEmbedding, MemoryItem.id == MemoryEmbedding.memory_id)
                    .where(
                        MemoryItem.account_id == acc_str,
                        MemoryItem.owner_id == own_str,
                        MemoryItem.status == MemoryStatus.ACTIVE.value,
                        or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now),
                        MemoryEmbedding.dimension == query_dimension,
                    )
                )
                if embedding_model is not None:
                    stmt = stmt.where(MemoryEmbedding.embedding_model == embedding_model)
                if memory_type:
                    stmt = stmt.where(
                        MemoryItem.memory_type == str(getattr(memory_type, "value", memory_type))
                    )
                stmt = stmt.order_by("distance").limit(limit)
                rows = (await session.execute(stmt)).all()

                candidates: List[Tuple[MemoryItem, float]] = []
                for item, dist in rows:
                    sim = max(0.0, min(1.0, 1.0 - float(dist)))
                    if sim >= min_similarity:
                        candidates.append((item, sim))
                return candidates

            # SQLite in-memory or fallback dialect: pure-Python vector math
            stmt = (
                select(MemoryItem, MemoryEmbedding.embedding)
                .join(MemoryEmbedding, MemoryItem.id == MemoryEmbedding.memory_id)
                .where(
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                    MemoryItem.status == MemoryStatus.ACTIVE.value,
                    or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now),
                    MemoryEmbedding.dimension == query_dimension,
                )
            )
            if embedding_model is not None:
                stmt = stmt.where(MemoryEmbedding.embedding_model == embedding_model)
            if memory_type:
                stmt = stmt.where(
                    MemoryItem.memory_type == str(getattr(memory_type, "value", memory_type))
                )

            rows = (await session.execute(stmt)).all()
            scored: List[Tuple[MemoryItem, float]] = []
            for item, emb_vec in rows:
                if emb_vec is not None:
                    sim = _cosine_similarity(query_vector, emb_vec)
                    if sim >= min_similarity:
                        scored.append((item, sim))

            scored.sort(key=lambda x: -x[1])
            return scored[:limit]

    async def lexical_search_candidates(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        query_terms: Sequence[str],
        *,
        memory_type: Optional[Union[MemoryType, str]] = None,
        limit: int = 50,
    ) -> List[MemoryItem]:
        """Lexical term candidate matching at the database query boundary."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        now = datetime.now(timezone.utc).replace(tzinfo=None)

        conditions = [
            MemoryItem.account_id == acc_str,
            MemoryItem.owner_id == own_str,
            MemoryItem.status == MemoryStatus.ACTIVE.value,
            or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now),
        ]
        if memory_type:
            conditions.append(
                MemoryItem.memory_type == str(getattr(memory_type, "value", memory_type))
            )

        if query_terms:
            term_conditions = []
            for term in query_terms[:10]:
                t = str(term).strip().lower()
                if t:
                    term_conditions.append(
                        or_(
                            MemoryItem.content.ilike(f"%{t}%"),
                            MemoryItem.normalized_content.ilike(f"%{t}%"),
                        )
                    )
            if term_conditions:
                conditions.append(or_(*term_conditions))

        stmt = select(MemoryItem).where(*conditions).limit(limit)

        async with self._get_session() as session:
            res = await session.execute(stmt)
            return list(res.scalars().all())

    # ---------------------------------------------------------------------------
    # Graph Relationship Traversal
    # ---------------------------------------------------------------------------

    async def add_relation(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        source_memory_id: Union[UUID, str],
        relation_type: str,
        target_memory_id: Union[UUID, str],
        confidence: float = 1.0,
    ) -> MemoryRelation:
        """Link two memory items with boundary check verifying both exist in tenant scope."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        src_id = _to_uuid_str(source_memory_id)
        tgt_id = _to_uuid_str(target_memory_id)

        async with self._get_session() as session:
            check_stmt = select(MemoryItem.id).where(
                MemoryItem.id.in_([src_id, tgt_id]),
                MemoryItem.account_id == acc_str,
                MemoryItem.owner_id == own_str,
            )
            found_ids = set((await session.execute(check_stmt)).scalars().all())

            if src_id not in found_ids or tgt_id not in found_ids:
                raise CrossTenantAccessError(
                    f"Cannot link memories across tenant boundaries or non-existent items: "
                    f"source {src_id} (found={src_id in found_ids}), "
                    f"target {tgt_id} (found={tgt_id in found_ids})"
                )

            relation = MemoryRelation(
                source_memory_id=src_id,
                relation_type=relation_type,
                target_memory_id=tgt_id,
                confidence=confidence,
            )
            session.add(relation)
            await session.flush()
            return relation

    async def get_related_memories(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        *,
        relation_type: Optional[str] = None,
        direction: str = "outgoing",
        min_confidence: float = 0.0,
    ) -> List[Tuple[MemoryRelation, MemoryItem]]:
        """Traverse graph relations, ensuring all traversed nodes remain in tenant boundary."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        mid_str = _to_uuid_str(memory_id)

        results: List[Tuple[MemoryRelation, MemoryItem]] = []

        now = datetime.now(timezone.utc).replace(tzinfo=None)
        async with self._get_session() as session:
            seed_exists = await session.scalar(
                select(MemoryItem.id).where(
                    MemoryItem.id == mid_str,
                    MemoryItem.account_id == acc_str,
                    MemoryItem.owner_id == own_str,
                    MemoryItem.status != MemoryStatus.DELETED.value,
                    or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now),
                )
            )
            if not seed_exists:
                raise MemoryNotFoundError(
                    f"Seed memory {mid_str} not found in scope ({acc_str}, {own_str})"
                )

            if direction in ("outgoing", "both"):
                stmt = (
                    select(MemoryRelation, MemoryItem)
                    .join(MemoryItem, MemoryRelation.target_memory_id == MemoryItem.id)
                    .where(
                        MemoryRelation.source_memory_id == mid_str,
                        MemoryItem.account_id == acc_str,
                        MemoryItem.owner_id == own_str,
                        MemoryItem.status != MemoryStatus.DELETED.value,
                        or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now),
                    )
                )
                if relation_type:
                    stmt = stmt.where(MemoryRelation.relation_type == relation_type)
                if min_confidence > 0.0:
                    stmt = stmt.where(MemoryRelation.confidence >= min_confidence)
                res = await session.execute(stmt)
                results.extend(res.all())

            if direction in ("incoming", "both"):
                stmt = (
                    select(MemoryRelation, MemoryItem)
                    .join(MemoryItem, MemoryRelation.source_memory_id == MemoryItem.id)
                    .where(
                        MemoryRelation.target_memory_id == mid_str,
                        MemoryItem.account_id == acc_str,
                        MemoryItem.owner_id == own_str,
                        MemoryItem.status != MemoryStatus.DELETED.value,
                        or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now),
                    )
                )
                if relation_type:
                    stmt = stmt.where(MemoryRelation.relation_type == relation_type)
                if min_confidence > 0.0:
                    stmt = stmt.where(MemoryRelation.confidence >= min_confidence)
                res = await session.execute(stmt)
                results.extend(res.all())

            return results

    # ---------------------------------------------------------------------------
    # Audit Logging
    # ---------------------------------------------------------------------------

    async def record_access(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        access_purpose: str,
        task_id: Optional[Union[UUID, str]] = None,
    ) -> MemoryAccessEvent:
        """Record an access event after verifying memory item ownership."""
        events = await self.batch_record_access(
            account_id, owner_id, [memory_id], access_purpose, task_id
        )
        if not events:
            raise MemoryNotFoundError(f"Memory item {memory_id} not found in scope for access recording")
        return events[0]

    async def batch_record_access(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_ids: Sequence[Union[UUID, str]],
        access_purpose: str,
        task_id: Optional[Union[UUID, str]] = None,
    ) -> List[MemoryAccessEvent]:
        """Record access events for multiple memory items within tenant scope."""
        if not memory_ids:
            return []

        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)
        target_ids = [_to_uuid_str(mid) for mid in memory_ids]
        tid_str = _to_uuid_str(task_id) if task_id else None

        async with self._get_session() as session:
            # Verify ownership
            check_stmt = select(MemoryItem.id).where(
                MemoryItem.id.in_(target_ids),
                MemoryItem.account_id == acc_str,
                MemoryItem.owner_id == own_str,
            )
            valid_ids = set((await session.execute(check_stmt)).scalars().all())

            events: List[MemoryAccessEvent] = []
            for mid in target_ids:
                if mid in valid_ids:
                    event = MemoryAccessEvent(
                        memory_id=mid,
                        task_id=tid_str,
                        access_purpose=access_purpose,
                    )
                    session.add(event)
                    events.append(event)

            if events:
                await session.flush()
            return events

    async def get_access_history(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        *,
        memory_id: Optional[Union[UUID, str]] = None,
        task_id: Optional[Union[UUID, str]] = None,
        limit: int = 50,
    ) -> List[MemoryAccessEvent]:
        """Query access history events scoped strictly by account_id and owner_id."""
        acc_str = _to_uuid_str(account_id)
        own_str = _to_uuid_str(owner_id)

        stmt = (
            select(MemoryAccessEvent)
            .join(MemoryItem, MemoryAccessEvent.memory_id == MemoryItem.id)
            .where(
                MemoryItem.account_id == acc_str,
                MemoryItem.owner_id == own_str,
            )
        )
        if memory_id:
            stmt = stmt.where(MemoryAccessEvent.memory_id == _to_uuid_str(memory_id))
        if task_id:
            stmt = stmt.where(MemoryAccessEvent.task_id == _to_uuid_str(task_id))

        stmt = stmt.order_by(MemoryAccessEvent.accessed_at.desc()).limit(limit)

        async with self._get_session() as session:
            res = await session.execute(stmt)
            return list(res.scalars().all())
