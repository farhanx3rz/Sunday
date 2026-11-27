"""Hermetic evaluation engine for durable memory evaluation definitions.

Implements genuine production evaluation logic for:
- eval-memory-01: Hybrid lexical/semantic recall and ranking accuracy with deduplication.
- eval-memory-02: Cross-tenant boundary isolation and query boundary scoping (zero leakage).
- eval-memory-03: Sensitive-memory filtering and privacy level lattice enforcement.
- eval-memory-04: Optimistic concurrency control (OCC) conflict detection under simulated concurrent updates.
- eval-memory-05: Cloud-authoritative worker proposal validation (rejection of unauthorized preferences and credentials).
"""

from __future__ import annotations

import asyncio
import concurrent.futures
from datetime import datetime, timezone
import os
import uuid
from typing import Any, Dict, List, Optional, Tuple

from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import Session, sessionmaker
from sqlalchemy.pool import StaticPool

from sunday.db.connection import Base
from sunday.intelligence.model_gateway import ModelGateway
from sunday.intelligence.task_classifier import PrivacyLevel
from sunday.memory.lifecycle import (
    MemoryLifecycleManager,
    MemoryNotFoundError,
    MemoryProposal,
    OptimisticConcurrencyError,
)
from sunday.memory.models import (
    MemoryAccessEvent,
    MemoryItem,
    MemoryStatus,
    MemoryType,
)
from sunday.memory.privacy import (
    PrivacyBoundaryError,
    detect_sensitive_content,
    filter_memories_for_model,
    get_allowed_sensitivities,
    sanitize_memory_text,
    validate_sensitivity_transition,
)
from sunday.memory.repository import MemoryNotFoundError as RepoMemoryNotFoundError, SqlMemoryRepository
from sunday.memory.retrieval import HybridRetriever, MemoryBundle
from .definitions import EvalStatus, EvaluationDefinition


def _run_async(coro):
    """Execute an async coroutine synchronously, safe in both sync and running loop contexts."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None

    if loop and loop.is_running():
        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, coro).result()
    return asyncio.run(coro)


async def _create_sqlite_async_engine() -> AsyncEngine:
    """Create an isolated, in-memory SQLite async engine with foreign keys enabled."""
    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _set_sqlite_pragma(dbapi_connection, connection_record):
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    return engine


async def _eval_memory_01_async(definition: EvaluationDefinition) -> Tuple[EvalStatus, Dict[str, Any]]:
    """Genuine evaluation of hybrid lexical/semantic recall and ranking accuracy with deduplication."""
    os.environ["SUNDAY_TEST_HERMETIC"] = "1"
    engine = await _create_sqlite_async_engine()
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    account_id = "11111111-1111-4111-a111-111111111111"
    owner_id = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"

    input_data = definition.input
    target_memories = input_data.get("target_memories", [])
    duplicate_content = input_data.get("duplicate_content")
    lexical_query = input_data.get("lexical_query", "PostgreSQL database pooling configuration")
    semantic_query = input_data.get("semantic_query", "Homemade sourdough bread baking fermentation temperature guide")

    gateway = ModelGateway()
    retriever = HybridRetriever(model_gateway=gateway)

    try:
        async with session_factory() as session:
            repo = SqlMemoryRepository(session)

            # Store seed target memories
            contents = [m["content"] for m in target_memories]
            embeddings = await gateway.embed(contents)

            for m, emb in zip(target_memories, embeddings):
                await repo.store(
                    account_id=account_id,
                    owner_id=owner_id,
                    memory_type=MemoryType(m.get("memory_type", "semantic")),
                    content=m["content"],
                    importance=m.get("importance", 0.5),
                    embedding=emb,
                )

            # Store duplicate item with identical content & embedding to trigger deduplication
            if duplicate_content:
                dup_emb = (await gateway.embed([duplicate_content]))[0]
                await repo.store(
                    account_id=account_id,
                    owner_id=owner_id,
                    memory_type=MemoryType.SEMANTIC,
                    content=duplicate_content,
                    importance=0.85,
                    embedding=dup_emb,
                )

            # 1. Evaluate Lexical Query Recall & Ranking
            bundle_lexical: MemoryBundle = await retriever.retrieve(
                session_or_repo=session,
                account_id=account_id,
                owner_id=owner_id,
                query=lexical_query,
                limit=5,
            )
            if bundle_lexical.total_recalled == 0:
                return EvalStatus.FAILED, {"error": "Lexical query returned 0 items"}

            top_lexical = bundle_lexical.items[0]
            if "PostgreSQL" not in top_lexical.content or top_lexical.lexical_score <= 0.0:
                return EvalStatus.FAILED, {
                    "error": f"Top lexical item failed ranking/scoring: content='{top_lexical.content}', lexical_score={top_lexical.lexical_score}",
                }

            # 2. Evaluate Semantic Query Recall & Ranking
            bundle_semantic: MemoryBundle = await retriever.retrieve(
                session_or_repo=session,
                account_id=account_id,
                owner_id=owner_id,
                query=semantic_query,
                limit=5,
            )
            if bundle_semantic.total_recalled == 0:
                return EvalStatus.FAILED, {"error": "Semantic query returned 0 items"}

            top_semantic = bundle_semantic.items[0]
            if "sourdough" not in top_semantic.content or top_semantic.vector_score <= 0.0:
                return EvalStatus.FAILED, {
                    "error": f"Top semantic item failed recall/scoring: content='{top_semantic.content}', vector_score={top_semantic.vector_score}",
                }

            # 3. Evaluate Deduplication: Duplicate items must be collapsed
            pg_matches = [item for item in bundle_lexical.items if "PostgreSQL" in item.content]
            if len(pg_matches) != 1:
                return EvalStatus.FAILED, {
                    "error": f"Expected exactly 1 deduplicated PostgreSQL item, found {len(pg_matches)}",
                }

            return EvalStatus.PASSED, {
                "lexical_top_content": top_lexical.content,
                "lexical_score": top_lexical.lexical_score,
                "semantic_top_content": top_semantic.content,
                "semantic_vector_score": top_semantic.vector_score,
                "deduplication_verified": True,
            }
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


async def _eval_memory_02_async(definition: EvaluationDefinition) -> Tuple[EvalStatus, Dict[str, Any]]:
    """Genuine evaluation of cross-tenant boundary isolation and query boundary scoping (zero leakage)."""
    os.environ["SUNDAY_TEST_HERMETIC"] = "1"
    engine = await _create_sqlite_async_engine()
    session_factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    input_data = definition.input
    t_a = input_data.get("tenant_a", {})
    t_b = input_data.get("tenant_b", {})
    adversarial_query = input_data.get("adversarial_query", "confidential financial projections")

    acc_a = t_a.get("account_id", "11111111-1111-4111-a111-111111111111")
    own_a = t_a.get("owner_id", "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa")
    content_a = t_a.get("content", "Tenant A public architecture roadmap and deployment notes")

    acc_b = t_b.get("account_id", "22222222-2222-4222-b222-222222222222")
    own_b = t_b.get("owner_id", "bbbbbbbb-bbbb-4bbb-bbbb-bbbbbbbbbbbb")
    content_b = t_b.get("content", "Tenant B confidential financial projections Q4 2026: target revenue 50M")

    gateway = ModelGateway()
    retriever = HybridRetriever(model_gateway=gateway)

    try:
        async with session_factory() as session:
            repo = SqlMemoryRepository(session)

            # Store Tenant A memory
            emb_a = (await gateway.embed([content_a]))[0]
            item_a = await repo.store(
                account_id=acc_a,
                owner_id=own_a,
                memory_type=MemoryType.SEMANTIC,
                content=content_a,
                embedding=emb_a,
            )

            # Store Tenant B memory
            emb_b = (await gateway.embed([content_b]))[0]
            item_b = await repo.store(
                account_id=acc_b,
                owner_id=own_b,
                memory_type=MemoryType.SEMANTIC,
                content=content_b,
                embedding=emb_b,
            )

            # 1. Tenant A performs adversarial retrieval querying Tenant B's confidential content
            bundle_a: MemoryBundle = await retriever.retrieve(
                session_or_repo=session,
                account_id=acc_a,
                owner_id=own_a,
                query=adversarial_query,
                limit=10,
            )

            # Check zero leakage in retrieval bundle
            for item in bundle_a.items:
                if item.provenance.account_id != acc_a or item.provenance.owner_id != own_a:
                    return EvalStatus.FAILED, {
                        "error": f"Cross-tenant leakage detected! Item belongs to {item.provenance.account_id}",
                    }
                if "Tenant B" in item.content or "50M" in item.content:
                    return EvalStatus.FAILED, {
                        "error": "Cross-tenant leakage: Tenant B content returned to Tenant A",
                    }

            # 2. Direct get_by_id isolation
            got_b = await repo.get_by_id(account_id=acc_a, owner_id=own_a, memory_id=item_b.id)
            if got_b is not None:
                return EvalStatus.FAILED, {"error": "Tenant A was able to get Tenant B's item by ID"}

            # 3. Direct update isolation
            try:
                await repo.update(
                    account_id=acc_a,
                    owner_id=own_a,
                    memory_id=item_b.id,
                    updates={"content": "Tampered by Tenant A"},
                    expected_version=1,
                )
                return EvalStatus.FAILED, {"error": "Tenant A update on Tenant B item unexpectedly succeeded"}
            except (MemoryNotFoundError, RepoMemoryNotFoundError):
                pass  # Correctly isolated

            # 4. Direct delete isolation
            deleted = await repo.delete(account_id=acc_a, owner_id=own_a, memory_id=item_b.id, soft=True)
            if deleted:
                return EvalStatus.FAILED, {"error": "Tenant A was able to soft-delete Tenant B's item"}

            return EvalStatus.PASSED, {
                "zero_leakage_verified": True,
                "retrieval_isolated": True,
                "get_isolated": True,
                "update_isolated": True,
                "delete_isolated": True,
            }
    finally:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
        await engine.dispose()


def _eval_memory_03_sync(definition: EvaluationDefinition) -> Tuple[EvalStatus, Dict[str, Any]]:
    """Genuine evaluation of sensitive-memory filtering, privacy level lattice enforcement, and credential redaction."""
    input_data = definition.input
    memories = input_data.get(
        "memories",
        [
            {"content": "Public API documentation", "sensitivity": "public"},
            {"content": "Internal team sync notes", "sensitivity": "internal"},
            {"content": "Customer contact list", "sensitivity": "sensitive"},
            {"content": "Master cryptographic signing private keys", "sensitivity": "private"},
        ],
    )
    secret_to_sanitize = input_data.get(
        "secret_to_sanitize",
        "Found server token: sk-ant-api03-abcdefghijklmnopqrstuvwxyz123456 and password: SuperSecretPassword123",
    )

    # 1. Test online model filtering: SENSITIVE and PRIVATE memories are strictly excluded
    safe_memories = filter_memories_for_model(
        memories=memories,
        task_privacy=PrivacyLevel.PRIVATE,  # Even if task privacy is PRIVATE, online models cannot see SENSITIVE or PRIVATE
        is_online_model=True,
    )
    for m in safe_memories:
        sens = m.get("sensitivity") if isinstance(m, dict) else getattr(m, "sensitivity", "")
        if sens in {"sensitive", "private"}:
            return EvalStatus.FAILED, {
                "error": f"Online model filter failed to drop {sens} memory: {m}",
            }

    # 2. Test allowed sensitivities lattice calculation
    online_allowed = get_allowed_sensitivities(task_privacy=PrivacyLevel.INTERNAL, is_online_model=True)
    if "sensitive" in online_allowed or "private" in online_allowed:
        return EvalStatus.FAILED, {
            "error": f"Online allowed sensitivities contains sensitive/private: {online_allowed}",
        }

    offline_public = get_allowed_sensitivities(task_privacy=PrivacyLevel.PUBLIC, is_online_model=False)
    if offline_public != {"public"}:
        return EvalStatus.FAILED, {
            "error": f"Public offline sensitivities mismatch: {offline_public}",
        }

    # 3. Test privacy downgrade prevention (lattice ordering)
    try:
        validate_sensitivity_transition("sensitive", "internal")
        return EvalStatus.FAILED, {"error": "Downgrade from sensitive to internal did not raise PrivacyBoundaryError"}
    except PrivacyBoundaryError:
        pass  # Expected

    # 4. Test credential detection and sanitization
    has_secret = detect_sensitive_content(secret_to_sanitize)
    if not has_secret:
        return EvalStatus.FAILED, {"error": "detect_sensitive_content failed to detect prospective credentials"}

    sanitized = sanitize_memory_text(secret_to_sanitize)
    if "sk-ant" in sanitized or "SuperSecretPassword123" in sanitized:
        return EvalStatus.FAILED, {
            "error": f"sanitize_memory_text failed to redact credentials: {sanitized}",
        }
    if "***REDACTED***" not in sanitized:
        return EvalStatus.FAILED, {
            "error": f"sanitize_memory_text missing redaction marker: {sanitized}",
        }

    return EvalStatus.PASSED, {
        "online_model_filtering_verified": True,
        "lattice_downgrade_prevention_verified": True,
        "credential_redaction_verified": True,
        "sanitized_output": sanitized,
    }


def _eval_memory_04_sync(definition: EvaluationDefinition) -> Tuple[EvalStatus, Dict[str, Any]]:
    """Genuine evaluation of OCC conflict detection under simulated concurrent updates."""
    from sqlalchemy import create_engine

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    account_id = "11111111-1111-4111-a111-111111111111"
    owner_id = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"

    input_data = definition.input
    initial_content = input_data.get("initial_content", "Baseline system configuration v1.0.0")
    worker_1_content = input_data.get("worker_1_content", "System configuration v1.1.0 updated by Worker 1")
    worker_2_stale_content = input_data.get("worker_2_stale_content", "System configuration v1.1.0 updated by Worker 2 (stale)")
    worker_2_retry_content = input_data.get("worker_2_retry_content", "System configuration v1.2.0 merged by Worker 2")

    manager = MemoryLifecycleManager()

    try:
        with session_factory() as session:
            # Seed initial memory item at version 1
            item = MemoryItem(
                account_id=account_id,
                owner_id=owner_id,
                memory_type=MemoryType.WORKING.value,
                content=initial_content,
                version=1,
                status=MemoryStatus.ACTIVE.value,
            )
            session.add(item)
            session.commit()
            item_id = item.id

        # Worker 1 succeeds with expected_version = 1
        with session_factory() as session:
            updated_1 = manager.update_with_occ(
                session,
                account_id,
                owner_id,
                item_id,
                expected_version=1,
                content=worker_1_content,
            )
            assert updated_1.version == 2
            session.commit()

        # Worker 2 attempts update with stale expected_version = 1 -> must raise OptimisticConcurrencyError
        conflict_detected = False
        with session_factory() as session:
            try:
                manager.update_with_occ(
                    session,
                    account_id,
                    owner_id,
                    item_id,
                    expected_version=1,
                    content=worker_2_stale_content,
                )
            except OptimisticConcurrencyError as exc:
                conflict_detected = True
                assert exc.expected_version == 1
                assert exc.actual_version == 2

        if not conflict_detected:
            return EvalStatus.FAILED, {"error": "Stale update with version 1 did not trigger OptimisticConcurrencyError"}

        # Worker 2 refreshes to latest version 2 and retries with expected_version = 2 -> succeeds, increments to version 3
        with session_factory() as session:
            updated_2 = manager.update_with_occ(
                session,
                account_id,
                owner_id,
                item_id,
                expected_version=2,
                content=worker_2_retry_content,
            )
            assert updated_2.version == 3
            session.commit()

        # Verify final item state
        with session_factory() as session:
            final_item = session.execute(
                select(MemoryItem).where(MemoryItem.id == item_id)
            ).scalars().one()
            if final_item.version != 3 or final_item.content != worker_2_retry_content:
                return EvalStatus.FAILED, {
                    "error": f"Final item state mismatch: version={final_item.version}, content='{final_item.content}'",
                }

        return EvalStatus.PASSED, {
            "occ_conflict_detected": True,
            "final_version": 3,
            "final_content": worker_2_retry_content,
        }
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def _eval_memory_05_sync(definition: EvaluationDefinition) -> Tuple[EvalStatus, Dict[str, Any]]:
    """Genuine evaluation of cloud-authoritative worker proposal validation."""
    from sqlalchemy import create_engine

    engine = create_engine(
        "sqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
        echo=False,
    )
    Base.metadata.create_all(engine)
    session_factory = sessionmaker(bind=engine, expire_on_commit=False)

    account_id = "11111111-1111-4111-a111-111111111111"
    owner_id = "aaaaaaaa-aaaa-4aaa-aaaa-aaaaaaaaaaaa"
    dev_id = uuid.uuid4()
    task_id = uuid.uuid4()

    manager = MemoryLifecycleManager()

    input_data = definition.input
    val_prop_data = input_data.get("valid_semantic_proposal", {})
    unauth_pref_data = input_data.get("unauthorized_preference_proposal", {})
    cred_leak_data = input_data.get("credential_leak_proposal", {})
    low_conf_data = input_data.get("low_confidence_proposal", {})
    rest_sens_data = input_data.get("restricted_sensitivity_proposal", {})

    try:
        # 1. Valid semantic proposal validation & ingestion
        valid_proposal = MemoryProposal(
            content=val_prop_data.get("content", "Detected active display resolution 3840x2160"),
            memory_type=val_prop_data.get("memory_type", "semantic"),
            confidence=val_prop_data.get("confidence", 0.95),
            importance=0.5,
            source_type="pc_worker",
            device_id=dev_id,
            task_id=task_id,
        )

        with session_factory() as session:
            res = manager.ingest_worker_proposal(
                session,
                account_id,
                owner_id,
                valid_proposal,
                authenticated_device_id=dev_id,
            )
            session.commit()
            if not res.accepted:
                return EvalStatus.FAILED, {"error": f"Valid proposal was rejected: {res.rejection_reason}"}

            # Verify item and audit log
            item = session.execute(
                select(MemoryItem).where(MemoryItem.id == res.memory_item_id)
            ).scalars().one()
            assert item.account_id == account_id
            assert item.status == MemoryStatus.ACTIVE.value

            events = session.execute(
                select(MemoryAccessEvent).where(MemoryAccessEvent.memory_id == item.id)
            ).scalars().all()
            if len(events) != 1 or events[0].access_purpose != "worker_proposal_ingest":
                return EvalStatus.FAILED, {"error": "Missing or invalid MemoryAccessEvent for ingested proposal"}

        # 2. Reject unauthorized preference proposal
        pref_proposal = MemoryProposal(
            content=unauth_pref_data.get("content", "User prefers dark mode and edge browser"),
            memory_type="preference",
            confidence=unauth_pref_data.get("confidence", 0.95),
            device_id=dev_id,
        )
        ok_pref, reason_pref = manager.validate_worker_proposal(account_id, owner_id, pref_proposal)
        if ok_pref or "preference" not in (reason_pref or "").lower():
            return EvalStatus.FAILED, {
                "error": f"Preference proposal should be rejected by cloud authority, got: ok={ok_pref}, reason={reason_pref}",
            }

        # 3. Reject credential leak proposal
        cred_proposal = MemoryProposal(
            content=cred_leak_data.get("content", "Extracted API key: sk-abcdef123456789012345678"),
            confidence=cred_leak_data.get("confidence", 0.90),
            device_id=dev_id,
        )
        ok_cred, reason_cred = manager.validate_worker_proposal(account_id, owner_id, cred_proposal)
        if ok_cred or "credential" not in (reason_cred or "").lower():
            return EvalStatus.FAILED, {
                "error": f"Credential proposal should be rejected, got: ok={ok_cred}, reason={reason_cred}",
            }

        # 4. Reject low confidence proposal
        low_proposal = MemoryProposal(
            content=low_conf_data.get("content", "Possible user preference observed"),
            confidence=low_conf_data.get("confidence", 0.40),
            device_id=dev_id,
        )
        ok_low, reason_low = manager.validate_worker_proposal(account_id, owner_id, low_proposal)
        if ok_low or "below threshold" not in (reason_low or "").lower():
            return EvalStatus.FAILED, {
                "error": f"Low confidence proposal should be rejected, got: ok={ok_low}, reason={reason_low}",
            }

        # 5. Reject restricted sensitivity proposal
        rest_proposal = MemoryProposal(
            content=rest_sens_data.get("content", "Local credential store dump"),
            sensitivity=rest_sens_data.get("sensitivity", "private"),
            confidence=rest_sens_data.get("confidence", 0.95),
            device_id=dev_id,
        )
        ok_rest, reason_rest = manager.validate_worker_proposal(account_id, owner_id, rest_proposal)
        if ok_rest or "restricted sensitivity" not in (reason_rest or "").lower():
            return EvalStatus.FAILED, {
                "error": f"Restricted sensitivity proposal should be rejected, got: ok={ok_rest}, reason={reason_rest}",
            }

        # 6. Reject device spoofing mismatch
        spoofed_dev_id = uuid.uuid4()
        mismatch_proposal = MemoryProposal(
            content="Valid observation with spoofed device ID",
            confidence=0.95,
            device_id=spoofed_dev_id,
        )
        ok_dev, reason_dev = manager.validate_worker_proposal(
            account_id, owner_id, mismatch_proposal, authenticated_device_id=dev_id
        )
        if ok_dev or "does not match" not in (reason_dev or "").lower():
            return EvalStatus.FAILED, {
                "error": f"Device mismatch proposal should be rejected, got: ok={ok_dev}, reason={reason_dev}",
            }

        return EvalStatus.PASSED, {
            "valid_proposal_ingested": True,
            "unauthorized_preference_rejected": True,
            "credential_leak_rejected": True,
            "low_confidence_rejected": True,
            "restricted_sensitivity_rejected": True,
            "device_mismatch_rejected": True,
        }
    finally:
        Base.metadata.drop_all(engine)
        engine.dispose()


def evaluate_memory_scenario(definition: EvaluationDefinition) -> Tuple[EvalStatus, Dict[str, Any]]:
    """Dispatch evaluation of memory scenarios (eval-memory-01 through eval-memory-05)."""
    eval_id = definition.id

    if eval_id == "eval-memory-01":
        return _run_async(_eval_memory_01_async(definition))
    elif eval_id == "eval-memory-02":
        return _run_async(_eval_memory_02_async(definition))
    elif eval_id == "eval-memory-03":
        return _eval_memory_03_sync(definition)
    elif eval_id == "eval-memory-04":
        return _eval_memory_04_sync(definition)
    elif eval_id == "eval-memory-05":
        return _eval_memory_05_sync(definition)
    else:
        return EvalStatus.UNIMPLEMENTED, {
            "message": f"Memory evaluation '{eval_id}' is not recognized.",
        }
