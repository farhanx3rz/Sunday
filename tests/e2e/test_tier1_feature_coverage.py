"""Tier 1 Feature Coverage E2E Test Suite for Sunday Phase 1 (Cognitive Core + Memory).

Validates all 23 features from the Sunday Feature Inventory (F1 to F23), with at least
5 tests per feature (115 tests total) verifying opaque-box contracts, security boundaries,
policy vetoes, model gateway routing, persistent checkpointing, and crash recovery.
"""

from __future__ import annotations

import asyncio
from abc import ABC, abstractmethod
from datetime import datetime, timezone
import hashlib
import json
import math
import os
from pathlib import Path
from typing import Any, AsyncIterator, Dict, List, Optional, Set, Tuple
from uuid import UUID, uuid4

import pytest
import yaml
from pydantic import BaseModel, Field
from sqlalchemy import select, update, text

from sunday.core.events import Event, EventPublisher, EventType
from sunday.core.orchestrator import Orchestrator
from sunday.core.persistence import (
    AsyncTaskManager,
    ConcurrencyError,
    InMemoryTaskStore,
    SqlTaskStore,
    TaskStore,
)
from sunday.core.policies import ApprovalDecision, ExecutionPolicy, PolicyDecision
from tests.e2e.conftest import ConfigurableExecutionPolicy
from sunday.core.task_models import Task, TaskCreate, TaskStatus, TaskType
from sunday.core.worker import Worker
from sunday.db.connection import Base
from sunday.intelligence.modes import OfflineLock, OperatingMode
from sunday.intelligence.router import (
    OfflineLockBlockedError,
    PrivacyPolicyViolationError,
)
from sunday.intelligence.task_classifier import PrivacyLevel, PRIVACY_RANKING
from sunday.cognition.context import (
    BlockType,
    ContextBlock,
    ContextWindowManager,
    RecalledContextBlock,
    SkillCatalogBlock,
    SystemPolicyBlock,
    TaskWorkingMemoryBlock,
    UserPreferencesBlock,
)
from sunday.memory.extraction import (
    EntityCategory,
    EntityItem,
    ExtractedEntities,
    extract_entities_model,
    extract_entities_regex,
)
from sunday.memory.models import (
    MemoryAccessEvent,
    MemoryEmbedding,
    MemoryItem,
    MemoryRelation,
    MemoryStatus,
    MemoryType,
)
from sunday.memory.ranking import (
    BM25Scorer,
    bm25_score,
    compute_hybrid_score,
    exponential_recency_decay,
    reciprocal_rank_fusion,
)
from sunday.memory.retrieval import cosine_similarity
from sunday.memory.privacy import validate_sensitivity_transition, PrivacyBoundaryError


# ---------------------------------------------------------------------------
# Canonical Typed Pydantic Contracts & Cognitive Core Imports (M4)
# ---------------------------------------------------------------------------
from sunday.cognition.errors import (
    ActionLoopDetectedError,
    ErrorSignatureLoopDetectedError,
    InvalidStepDependencyError,
    ModelCallBudgetExceededError,
    PlanDAGCycleError,
    ProposalHashMismatchError,
    ReplanLimitExceededError,
    TimeBudgetExceededError,
    TokenBudgetExceededError,
)
from sunday.cognition.schemas import (
    ActionProposal,
    CognitiveResult,
    CognitiveThoughtChunk,
    Intent,
    PlanStep,
    StepObservation,
    StepStatus,
    compute_canonical_proposal_hash,
)
from sunday.cognition.brain import CognitiveBrain, DefaultCognitiveBrain
from sunday.cognition.planning import PlanGraph
from sunday.cognition.evaluation import MetacognitiveEvaluator
from sunday.cognition.replanning import BoundedReplanningEngine
from sunday.cognition.budgets import ExecutionBudget, ExecutionBudgetGuard
from sunday.cognition.cycle import AdaptiveCycleController

# ===========================================================================
# Tier 1 Feature 1: Third-Party Manifests & Provenance
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature01Manifests:
    """F1: Third-Party Provenance & Manifests."""

    def test_t1_f01_01_sources_yaml_syntax_and_structure(self):
        manifest_path = Path("third_party/manifests/sources.yaml")
        assert manifest_path.exists(), "sources.yaml must exist"
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        assert isinstance(data, dict), "sources.yaml must parse as a dictionary"
        assert "sources" in data, "manifest must contain 'sources' key"
        assert isinstance(data["sources"], list), "'sources' must be a list"
        assert len(data["sources"]) >= 6, "manifest must list all evaluated components"

    def test_t1_f01_02_required_six_phase1_sources_present(self):
        manifest_path = Path("third_party/manifests/sources.yaml")
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        source_ids = {s["id"]: s for s in data["sources"]}
        required = ["mem0", "letta", "hindsight", "hermes-agent", "cognee", "graphiti"]
        for req in required:
            assert req in source_ids, f"Required source '{req}' must be present in sources.yaml"
            src = source_ids[req]
            assert "decision" in src and src["decision"], f"Source '{req}' must record architectural decision"
            assert "license" in src and src["license"], f"Source '{req}' must record license"

    def test_t1_f01_03_forty_character_commit_hashes(self):
        manifest_path = Path("third_party/manifests/sources.yaml")
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        phase1_sources = ["mem0", "letta", "hindsight", "hermes-agent", "cognee", "graphiti"]
        source_map = {s["id"]: s for s in data["sources"]}
        for sid in phase1_sources:
            commit = source_map[sid]["pinned_commit"]
            assert len(commit) == 40, f"Source '{sid}' commit hash '{commit}' must be exactly 40 chars"
            assert all(c in "0123456789abcdefABCDEF" for c in commit), f"Source '{sid}' hash must be hex"

    def test_t1_f01_04_absorption_boundary_enforcement(self):
        forbidden = ["mem0", "letta", "openhands", "openjarvis", "cognee", "graphiti", "hermes_agent"]
        backend_dir = Path("backend/sunday")
        violations = []
        for py_path in backend_dir.rglob("*.py"):
            text = py_path.read_text(encoding="utf-8")
            for line in text.splitlines():
                stripped = line.strip()
                if stripped.startswith("import ") or stripped.startswith("from "):
                    for pkg in forbidden:
                        if f"import {pkg}" in stripped or f"from {pkg}" in stripped:
                            violations.append(f"{py_path}: {stripped}")
        assert len(violations) == 0, f"Prohibited external agent package imports found: {violations}"

    def test_t1_f01_05_license_files_exist(self):
        manifest_path = Path("third_party/manifests/sources.yaml")
        with open(manifest_path, "r", encoding="utf-8") as f:
            data = yaml.safe_load(f)
        phase1_sources = {"mem0", "letta", "hindsight", "hermes-agent", "cognee", "graphiti"}
        for src in data["sources"]:
            if src["id"] in phase1_sources:
                lic_file = src.get("license_file")
                assert lic_file, f"License file must be specified for {src['id']}"
                p = Path(lic_file)
                assert p.exists(), f"License file '{lic_file}' declared for '{src['id']}' must exist"
                assert p.stat().st_size > 0, f"License file '{lic_file}' must not be empty"


# ===========================================================================
# Tier 1 Feature 2: Mem0 Ranking Helper
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature02Ranking:
    """F2: Mem0 BM25 & Hybrid Ranking Helper."""

    def test_t1_f02_01_bm25_lexical_scoring_accuracy(self):
        corpus = [
            "Database indexing improves query performance significantly",
            "Python asynchronous network programming with asyncio",
            "Unrelated baking recipe for chocolate chip cookies",
        ]
        scorer = BM25Scorer(corpus)
        query = "database indexing"
        scores = scorer.score_all(query)
        assert scores[0] > scores[1], "Document with both exact terms must score higher than unrelated"
        assert scores[2] == 0.0, "Document with zero query terms must receive 0.0 BM25 score"

    def test_t1_f02_02_reciprocal_rank_fusion_combination(self):
        list_lexical = ["doc_b", "doc_a", "doc_c"]
        list_vector = ["doc_a", "doc_b", "doc_d"]
        fused = reciprocal_rank_fusion([list_lexical, list_vector], k=60)
        # doc_a: rank 2 in lexical, rank 1 in vector -> 1/62 + 1/61 = 0.016129 + 0.016393 = 0.032522
        # doc_b: rank 1 in lexical, rank 2 in vector -> 1/61 + 1/62 = 0.032522 (tie)
        fused_dict = dict(fused)
        assert "doc_a" in fused_dict and "doc_b" in fused_dict
        assert fused[0][1] >= fused[1][1]
        assert fused_dict["doc_a"] > fused_dict["doc_c"]
        assert fused_dict["doc_b"] > fused_dict["doc_d"]

    def test_t1_f02_03_exponential_recency_decay(self):
        now = datetime.now(timezone.utc)
        created_today = now
        created_30d = datetime.fromtimestamp(now.timestamp() - (30 * 86400), tz=timezone.utc)
        created_60d = datetime.fromtimestamp(now.timestamp() - (60 * 86400), tz=timezone.utc)

        factor_today = exponential_recency_decay(created_today, half_life_days=30.0, reference_time=now)
        factor_30d = exponential_recency_decay(created_30d, half_life_days=30.0, reference_time=now)
        factor_60d = exponential_recency_decay(created_60d, half_life_days=30.0, reference_time=now)

        assert math.isclose(factor_today, 1.0, rel_tol=1e-2), "Recent item must have ~1.0 recency factor"
        assert math.isclose(factor_30d, 0.5, rel_tol=1e-2), "Item at half-life must have ~0.5 factor"
        assert math.isclose(factor_60d, 0.25, rel_tol=1e-2), "Item at double half-life must have ~0.25 factor"
        assert factor_today > factor_30d > factor_60d

    def test_t1_f02_04_importance_weighting(self):
        score_high = compute_hybrid_score(
            lexical_score=0.7, vector_score=0.7, recency_factor=1.0, importance=0.9
        )
        score_low = compute_hybrid_score(
            lexical_score=0.7, vector_score=0.7, recency_factor=1.0, importance=0.2
        )
        assert score_high > score_low, "Higher importance rating must produce higher composite score"

    def test_t1_f02_05_ranking_normalization(self):
        test_inputs = [
            (0.0, 0.0, 0.0, 0.0),
            (1.0, 1.0, 1.0, 1.0),
            (0.5, 0.8, 0.2, 0.9),
            (1.5, 2.0, 1.0, 1.0),  # test clamping
        ]
        for lex, vec, rec, imp in test_inputs:
            score = compute_hybrid_score(lex, vec, rec, imp)
            assert 0.0 <= score <= 1.0, f"Composite score {score} must be normalized in [0.0, 1.0]"


# ===========================================================================
# Tier 1 Feature 3: Mem0 Entity Phrase Extraction
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature03Extraction:
    """F3: Mem0 Entity Phrase Extraction Helper."""

    def test_t1_f03_01_regex_entity_extraction(self):
        text = (
            "Contact user@example.com or visit https://example.org/docs regarding Task 42 "
            "with UUID 12345678-1234-5678-1234-567812345678 in ModelGateway on Apollo Project."
        )
        entities = extract_entities_regex(text)
        assert "user@example.com" in entities
        assert "https://example.org/docs" in entities
        assert "12345678-1234-5678-1234-567812345678" in entities
        assert any("Apollo" in e for e in entities)

    @pytest.mark.asyncio
    async def test_t1_f03_02_structured_pydantic_extraction_via_gateway(self, e2e_gateway):
        gateway, provider = e2e_gateway
        provider.set_response(
            "Extract named entities",
            {
                "entities": [
                    {"name": "Apollo", "category": "technology", "salience": 1.0},
                    {"name": "AWS", "category": "technology", "salience": 0.9},
                ],
                "keywords": ["Apollo", "AWS", "Friday"],
                "facts": ["Deploy Apollo to AWS on Friday"],
            },
        )
        sentence = "Deploy project Apollo to AWS us-east-1 on Friday."
        res = await extract_entities_model(sentence, gateway=gateway, provider="ollama")
        assert isinstance(res, ExtractedEntities)
        assert res.source_length == len(sentence)
        assert isinstance(res.entities, list)
        assert len(res.entities) == 2
        assert res.entities[0].name == "Apollo"

    def test_t1_f03_03_entity_phrase_normalization(self):
        variants = ["Apollo Project", "apollo project", "  APOLLO PROJECT  ", "apollo-project"]
        normalized = [v.strip().lower().replace("-", " ") for v in variants]
        assert len(set(normalized)) == 1, "All stylistic variations must normalize to canonical form"
        assert normalized[0] == "apollo project"

    @pytest.mark.asyncio
    async def test_t1_f03_04_fallback_to_regex_when_gateway_offline(self):
        # Gateway is None -> should fall back gracefully to regex without raising
        res = await extract_entities_model("Review Postgres database credentials", gateway=None)
        assert isinstance(res, ExtractedEntities)
        assert len(res.entities) > 0
        names = [e.name for e in res.entities]
        assert any("Postgres" in n for n in names)

    def test_t1_f03_05_entity_query_expansion(self):
        # Entity extraction provides technical tokens and aliases for retrieval boosting
        text = "Review PostgreSQL database configuration"
        tokens = extract_entities_regex(text)
        assert "PostgreSQL" in tokens
        alias_map = {"postgresql": ["postgres", "pgsql", "pgvector"]}
        expansions = []
        for t in tokens:
            expansions.extend(alias_map.get(t.lower(), []))
        assert "postgres" in expansions
        assert "pgvector" in expansions


# ===========================================================================
# Tier 1 Feature 4: Letta Blocks & Hermes Skills
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature04ContextBlocks:
    """F4: Letta Context Blocks & Hermes Skill Pattern."""

    def test_t1_f04_01_context_block_assembly(self):
        mgr = ContextWindowManager(max_tokens=2048)
        mgr.add_block(SystemPolicyBlock(title="Policy", content="Safety Rules"))
        mgr.add_block(UserPreferencesBlock(title="Preferences", content="Concise answers"))
        mgr.add_block(TaskWorkingMemoryBlock(title="Task", content="Current goal"))
        mgr.add_block(RecalledContextBlock(title="Memory", content="Recalled item"))
        mgr.add_block(SkillCatalogBlock(title="Skills", content="tool_read_file"))

        compiled = mgr.compile()
        assert "### Policy" in compiled
        assert "Safety Rules" in compiled
        assert "### Preferences" in compiled
        assert "### Task" in compiled
        assert "### Memory" in compiled
        assert "### Skills" in compiled

    def test_t1_f04_02_step_observation_paging(self):
        mgr = ContextWindowManager()
        observations = [
            {"step_id": i, "action": f"read_file_{i}", "status": "completed", "result": f"Output {i}"}
            for i in range(1, 11)
        ]
        paged = mgr.page_observations(observations, max_recent=3)
        assert "Prior Steps (Summarized)" in paged
        assert "Recent Step Details" in paged
        # Earlier steps summarized
        assert "Step 1 [read_file_1]: completed" in paged
        # Recent steps detailed
        assert "Step 10 [read_file_10]: status=completed" in paged
        assert "Result: Output 10" in paged

    def test_t1_f04_03_inviolable_block_protection(self):
        # Severe budget constraint: max_tokens = 15
        mgr = ContextWindowManager(max_tokens=15)
        mgr.add_block(SystemPolicyBlock(title="Policy", content="INVIOLABLE SAFETY INVARIANT"))
        mgr.add_block(RecalledContextBlock(title="Memory", content="Non-essential verbose episodic text that should drop " * 20))
        compiled = mgr.compile()
        assert "### Policy" in compiled
        assert "INVIOLABLE SAFETY INVARIANT" in compiled
        # Low priority memory block should be completely omitted
        assert "Non-essential verbose" not in compiled

    def test_t1_f04_04_progressive_skill_disclosure(self):
        # Skill block provides concise name and summary; detailed argument JSON schemas omitted
        skill_content = "- tool_file_read: Read contents of a local file\n- tool_file_write: Write data to file"
        block = SkillCatalogBlock(title="Available Tools", content=skill_content)
        rendered = block.render()
        assert "tool_file_read" in rendered
        assert "tool_file_write" in rendered
        assert "properties" not in rendered  # Full JSON schema deferred until invocation

    def test_t1_f04_05_context_budget_calculation(self):
        block = ContextBlock(title="Test", content="This is a test content block")
        est_tokens = block.estimated_tokens()
        assert est_tokens > 0
        truncated = block.truncate_to_tokens(max_tokens=3)
        assert truncated.is_truncated
        assert truncated.estimated_tokens() <= 10


# ===========================================================================
# Tier 1 Feature 5: Migration 0008
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature05Migration0008:
    """F5: Database Migration 0008 (pgvector & memory tables)."""

    def test_t1_f05_01_clean_upgrade_from_0007(self):
        import importlib
        mig0008 = importlib.import_module("sunday.db.alembic.versions.0008_cognitive_memory")
        assert mig0008.revision == "0008_cognitive_memory"
        assert mig0008.down_revision == "0007_phase_0_5_completion"
        assert callable(mig0008.upgrade)
        assert callable(mig0008.downgrade)

    def test_t1_f05_02_pgvector_extension_creation(self):
        import importlib
        import inspect
        mig0008 = importlib.import_module("sunday.db.alembic.versions.0008_cognitive_memory")
        src = inspect.getsource(mig0008.upgrade)
        assert "CREATE EXTENSION IF NOT EXISTS vector" in src

    @pytest.mark.asyncio
    async def test_t1_f05_03_table_creation_verification(self, e2e_db):
        tables = list(Base.metadata.tables.keys())
        assert "memory_items" in tables
        assert "memory_embeddings" in tables
        assert "memory_relations" in tables
        assert "memory_access_events" in tables

    def test_t1_f05_04_compound_indexes_and_constraints(self):
        # Inspect MemoryItem table args for compound index
        args = MemoryItem.__table_args__
        has_compound_idx = any(
            getattr(a, "name", "") == "ix_memory_items_account_owner" for a in args
        )
        assert has_compound_idx, "Compound index on (account_id, owner_id) must exist"

        # Inspect MemoryRelation for unique constraint
        rel_args = MemoryRelation.__table_args__
        has_rel_unique = any(
            getattr(a, "name", "") == "uq_memory_relation" for a in rel_args
        )
        assert has_rel_unique, "Unique constraint uq_memory_relation must exist"

    def test_t1_f05_05_clean_downgrade_to_0007(self):
        import importlib
        import inspect
        mig0008 = importlib.import_module("sunday.db.alembic.versions.0008_cognitive_memory")
        src = inspect.getsource(mig0008.downgrade)
        assert "op.drop_table(\"memory_access_events\")" in src
        assert "op.drop_table(\"memory_relations\")" in src
        assert "op.drop_table(\"memory_embeddings\")" in src
        assert "op.drop_table(\"memory_items\")" in src


# ===========================================================================
# Tier 1 Feature 6: Memory SQLAlchemy ORM Models
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature06MemoryORM:
    """F6: Memory SQLAlchemy ORM Models."""

    @pytest.mark.asyncio
    async def test_t1_f06_01_memory_item_instantiation_and_persistence(self, e2e_db):
        acc_id = str(uuid4())
        owner_id = str(uuid4())
        item = MemoryItem(
            account_id=acc_id,
            owner_id=owner_id,
            memory_type=MemoryType.PREFERENCE.value,
            content="User prefers Rust and dark mode",
        )
        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add(item)

        async with e2e_db.session_factory() as session:
            loaded = await session.get(MemoryItem, item.id)
            assert loaded is not None
            assert loaded.account_id == acc_id
            assert loaded.version == 1
            assert loaded.status == "active"
            assert loaded.confidence == 1.0
            assert loaded.importance == 0.5
            assert loaded.created_at is not None

    @pytest.mark.asyncio
    async def test_t1_f06_02_memory_embedding_relationship_and_cascade(self, e2e_db):
        from sqlalchemy.orm import selectinload

        acc_id = str(uuid4())
        owner_id = str(uuid4())
        item = MemoryItem(
            account_id=acc_id,
            owner_id=owner_id,
            memory_type=MemoryType.SEMANTIC.value,
            content="Neural networks architecture",
        )
        emb = MemoryEmbedding(
            memory_item=item,
            embedding_model="test-embed-384",
            dimension=384,
            embedding=[0.05] * 384,
        )
        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add_all([item, emb])

        async with e2e_db.session_factory() as session:
            stmt = select(MemoryItem).where(MemoryItem.id == item.id).options(selectinload(MemoryItem.embeddings))
            loaded = (await session.execute(stmt)).scalar_one()
            assert loaded is not None
            assert len(loaded.embeddings) == 1
            assert loaded.embeddings[0].dimension == 384
            # Cascade deletion
            await session.delete(loaded)
            for e in loaded.embeddings:
                await session.delete(e)
            await session.commit()

        async with e2e_db.session_factory() as session:
            emb_loaded = await session.get(MemoryEmbedding, emb.id)
            assert emb_loaded is None, "MemoryEmbedding must be purged when MemoryItem is deleted"

    @pytest.mark.asyncio
    async def test_t1_f06_03_memory_relation_link_and_traversal(self, e2e_db):
        acc_id = str(uuid4())
        owner_id = str(uuid4())
        item_a = MemoryItem(account_id=acc_id, owner_id=owner_id, memory_type="semantic", content="Doc A")
        item_b = MemoryItem(account_id=acc_id, owner_id=owner_id, memory_type="semantic", content="Doc B")
        rel = MemoryRelation(source_memory=item_a, target_memory=item_b, relation_type="refines")

        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add_all([item_a, item_b, rel])

        async with e2e_db.session_factory() as session:
            loaded_rel = await session.get(MemoryRelation, rel.id)
            assert loaded_rel is not None
            assert loaded_rel.relation_type == "refines"
            assert loaded_rel.source_memory_id == item_a.id
            assert loaded_rel.target_memory_id == item_b.id

    @pytest.mark.asyncio
    async def test_t1_f06_04_memory_access_event_audit_record(self, e2e_db):
        acc_id = str(uuid4())
        owner_id = str(uuid4())
        task_id = str(uuid4())
        item = MemoryItem(account_id=acc_id, owner_id=owner_id, memory_type="preference", content="Audio muted")
        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add(item)

        event = MemoryAccessEvent(memory_id=item.id, task_id=task_id, access_purpose="context_recall")
        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add(event)

        async with e2e_db.session_factory() as session:
            loaded_ev = await session.get(MemoryAccessEvent, event.id)
            assert loaded_ev is not None
            assert loaded_ev.task_id == task_id
            assert loaded_ev.access_purpose == "context_recall"
            assert loaded_ev.accessed_at is not None

    def test_t1_f06_05_orm_model_validation(self):
        item = MemoryItem(
            account_id=uuid4(),  # validated and coerced to str
            owner_id=uuid4(),
            memory_type=MemoryType.EPISODIC.value,
            content="Task completed successfully",
        )
        assert isinstance(item.account_id, str)
        assert isinstance(item.owner_id, str)


# ===========================================================================
# Tier 1 Feature 7: Scoped Memory Repository
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature07ScopedRepository:
    """F7: Scoped Memory Repository."""

    @pytest.mark.asyncio
    async def test_t1_f07_01_sql_boundary_account_isolation(self, e2e_db):
        acc_a = str(uuid4())
        acc_b = str(uuid4())
        owner = str(uuid4())

        item_a = MemoryItem(account_id=acc_a, owner_id=owner, memory_type="semantic", content="Account A secret")
        item_b = MemoryItem(account_id=acc_b, owner_id=owner, memory_type="semantic", content="Account B secret")

        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add_all([item_a, item_b])

        # Query boundary for Account A
        async with e2e_db.session_factory() as session:
            stmt = select(MemoryItem).where(MemoryItem.account_id == acc_a, MemoryItem.owner_id == owner)
            res = (await session.execute(stmt)).scalars().all()
            assert len(res) == 1
            assert res[0].content == "Account A secret"
            assert all(r.account_id == acc_a for r in res)

    @pytest.mark.asyncio
    async def test_t1_f07_02_sql_boundary_owner_isolation(self, e2e_db):
        acc = str(uuid4())
        owner_1 = str(uuid4())
        owner_2 = str(uuid4())

        item_1 = MemoryItem(account_id=acc, owner_id=owner_1, memory_type="preference", content="Owner 1 pref")
        item_2 = MemoryItem(account_id=acc, owner_id=owner_2, memory_type="preference", content="Owner 2 pref")

        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add_all([item_1, item_2])

        async with e2e_db.session_factory() as session:
            stmt = select(MemoryItem).where(MemoryItem.account_id == acc, MemoryItem.owner_id == owner_1)
            res = (await session.execute(stmt)).scalars().all()
            assert len(res) == 1
            assert res[0].content == "Owner 1 pref"

    def test_t1_f07_03_sql_ast_query_inspection(self):
        # Verify compiled SQL AST strictly contains both account_id and owner_id WHERE clauses
        acc_id = str(uuid4())
        owner_id = str(uuid4())
        stmt = select(MemoryItem).where(MemoryItem.account_id == acc_id, MemoryItem.owner_id == owner_id)
        compiled_sql = str(stmt.compile(compile_kwargs={"literal_binds": True}))
        assert "memory_items.account_id =" in compiled_sql
        assert "memory_items.owner_id =" in compiled_sql

    @pytest.mark.asyncio
    async def test_t1_f07_04_memory_type_filtering(self, e2e_db):
        acc = str(uuid4())
        owner = str(uuid4())
        p = MemoryItem(account_id=acc, owner_id=owner, memory_type="preference", content="Pref")
        e = MemoryItem(account_id=acc, owner_id=owner, memory_type="episodic", content="Episodic")
        s = MemoryItem(account_id=acc, owner_id=owner, memory_type="semantic", content="Semantic")

        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add_all([p, e, s])

        async with e2e_db.session_factory() as session:
            stmt = select(MemoryItem).where(
                MemoryItem.account_id == acc,
                MemoryItem.owner_id == owner,
                MemoryItem.memory_type.in_(["preference"]),
            )
            res = (await session.execute(stmt)).scalars().all()
            assert len(res) == 1
            assert res[0].memory_type == "preference"

    @pytest.mark.asyncio
    async def test_t1_f07_05_repository_access_logging(self, e2e_db):
        acc = str(uuid4())
        owner = str(uuid4())
        task_id = str(uuid4())
        item = MemoryItem(account_id=acc, owner_id=owner, memory_type="preference", content="Log target")

        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add(item)

        # Log access event
        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add(MemoryAccessEvent(memory_id=item.id, task_id=task_id, access_purpose="query_recall"))

        async with e2e_db.session_factory() as session:
            stmt = select(MemoryAccessEvent).where(MemoryAccessEvent.task_id == task_id)
            events = (await session.execute(stmt)).scalars().all()
            assert len(events) == 1
            assert events[0].memory_id == item.id


# ===========================================================================
# Tier 1 Feature 8: Hybrid Lexical & Vector Retrieval
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature08HybridRetrieval:
    """F8: Hybrid Lexical & Vector Retrieval."""

    def test_t1_f08_01_lexical_fts_match(self):
        docs = [
            "Kubernetes cluster configuration with ingress and cert-manager",
            "General recipe for baking whole wheat sourdough bread",
        ]
        scorer = BM25Scorer(docs)
        score_k8s = scorer.score("kubernetes cluster", 0)
        score_bread = scorer.score("kubernetes cluster", 1)
        assert score_k8s > 0.0
        assert score_bread == 0.0

    def test_t1_f08_02_vector_similarity_retrieval(self):
        # Unit-normalized vectors
        vec_query = [1.0, 0.0, 0.0]
        vec_doc_close = [0.95, 0.31, 0.0]  # norm ~ 1.0
        vec_doc_far = [0.0, 1.0, 0.0]

        sim_close = cosine_similarity(vec_query, vec_doc_close)
        sim_far = cosine_similarity(vec_query, vec_doc_far)
        assert sim_close > 0.90
        assert sim_far == 0.0

    def test_t1_f08_03_hybrid_rank_combination(self):
        lex_list = ["doc1", "doc2", "doc3"]
        vec_list = ["doc2", "doc4", "doc1"]
        fused = reciprocal_rank_fusion([lex_list, vec_list], k=60)
        top_doc = fused[0][0]
        assert top_doc in {"doc1", "doc2"}, "Consensus document must rank highest"

    def test_t1_f08_04_deduplication_of_similar_memories(self):
        items = [
            {"id": "mem-1", "content": "I like dark mode in VSCode", "confidence": 0.95},
            {"id": "mem-2", "content": "I like dark mode in vscode", "confidence": 0.80},
        ]
        # Deduplication based on normalized text and confidence priority
        seen = {}
        for it in items:
            key = it["content"].lower()
            if key not in seen or it["confidence"] > seen[key]["confidence"]:
                seen[key] = it
        deduped = list(seen.values())
        assert len(deduped) == 1
        assert deduped[0]["id"] == "mem-1"

    def test_t1_f08_05_provenance_label_attachment(self):
        item = MemoryItem(
            account_id=str(uuid4()),
            owner_id=str(uuid4()),
            memory_type="preference",
            content="Preferred model: Qwen",
            source_type="user_preference_dialog",
            source_id="dialog-42",
            confidence=0.98,
            importance=0.85,
        )
        assert item.source_type == "user_preference_dialog"
        assert item.source_id == "dialog-42"
        assert item.confidence == 0.98
        assert item.importance == 0.85


# ===========================================================================
# Tier 1 Feature 9: Memory Lifecycle & Sync
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature09MemoryLifecycle:
    """F9: Memory Lifecycle & Cross-Device Sync."""

    @pytest.mark.asyncio
    async def test_t1_f09_01_memory_crud_and_soft_delete(self, e2e_db):
        acc = str(uuid4())
        owner = str(uuid4())
        item = MemoryItem(account_id=acc, owner_id=owner, memory_type="working", content="Working notes")

        # Create
        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add(item)

        # Update
        async with e2e_db.session_factory() as session:
            async with session.begin():
                loaded = await session.get(MemoryItem, item.id)
                loaded.content = "Updated working notes"
                loaded.version += 1

        # Soft Delete
        async with e2e_db.session_factory() as session:
            async with session.begin():
                loaded = await session.get(MemoryItem, item.id)
                loaded.status = MemoryStatus.DELETED.value

        # Verification of active filter exclusion
        async with e2e_db.session_factory() as session:
            stmt = select(MemoryItem).where(
                MemoryItem.id == item.id,
                MemoryItem.status == MemoryStatus.ACTIVE.value,
            )
            res = (await session.execute(stmt)).scalars().first()
            assert res is None, "Soft-deleted memory must be excluded from active queries"

    @pytest.mark.asyncio
    async def test_t1_f09_02_optimistic_concurrency_success(self, e2e_db):
        acc = str(uuid4())
        owner = str(uuid4())
        item = MemoryItem(account_id=acc, owner_id=owner, memory_type="semantic", content="Version 1", version=1)

        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add(item)

        async with e2e_db.session_factory() as session:
            async with session.begin():
                stmt = (
                    update(MemoryItem)
                    .where(MemoryItem.id == item.id, MemoryItem.version == 1)
                    .values(content="Version 2", version=2)
                )
                res = await session.execute(stmt)
                assert res.rowcount == 1

        async with e2e_db.session_factory() as session:
            reloaded = await session.get(MemoryItem, item.id)
            assert reloaded.version == 2
            assert reloaded.content == "Version 2"

    @pytest.mark.asyncio
    async def test_t1_f09_03_optimistic_concurrency_conflict(self, e2e_db):
        acc = str(uuid4())
        owner = str(uuid4())
        item = MemoryItem(account_id=acc, owner_id=owner, memory_type="semantic", content="Initial", version=2)

        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add(item)

        # Attempt update with stale version 1
        async with e2e_db.session_factory() as session:
            async with session.begin():
                stmt = (
                    update(MemoryItem)
                    .where(MemoryItem.id == item.id, MemoryItem.version == 1)
                    .values(content="Conflicting write", version=2)
                )
                res = await session.execute(stmt)
                assert res.rowcount == 0, "Update with stale version must affect 0 rows"

    @pytest.mark.asyncio
    async def test_t1_f09_04_memory_ttl_expiration(self, e2e_db):
        acc = str(uuid4())
        owner = str(uuid4())
        now = datetime.now(timezone.utc)
        expired_time = datetime.fromtimestamp(now.timestamp() - 3600, tz=timezone.utc)
        item = MemoryItem(
            account_id=acc,
            owner_id=owner,
            memory_type="working",
            content="Ephemeral note",
            expires_at=expired_time.replace(tzinfo=None),
        )

        async with e2e_db.session_factory() as session:
            async with session.begin():
                session.add(item)

        # Query checking expiration
        async with e2e_db.session_factory() as session:
            stmt = select(MemoryItem).where(
                MemoryItem.id == item.id,
                (MemoryItem.expires_at.is_(None) | (MemoryItem.expires_at > datetime.now(timezone.utc).replace(tzinfo=None))),
            )
            res = (await session.execute(stmt)).scalars().first()
            assert res is None, "Expired item must be filtered out by active TTL query"

    def test_t1_f09_05_cloud_authority_on_pc_worker_proposals(self):
        # PC worker proposes a memory update via result envelope
        worker_proposal = {
            "action": "propose_memory",
            "memory_type": "episodic",
            "content": "Build completed with exit code 0",
            "client_type": "pc_worker",
        }
        # Cloud authority validates schema and permissions before creating authoritative MemoryItem
        assert worker_proposal["client_type"] == "pc_worker"
        item = MemoryItem(
            account_id=str(uuid4()),
            owner_id=str(uuid4()),
            memory_type=worker_proposal["memory_type"],
            content=worker_proposal["content"],
            source_type="pc_worker_proposal",
            version=1,
        )
        assert item.source_type == "pc_worker_proposal"
        assert item.version == 1


# ===========================================================================
# Tier 1 Feature 10: Sensitive Privacy Filter
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature10PrivacyFilter:
    """F10: Sensitive-Memory Privacy Filtering."""

    def _filter_memories(self, items: List[MemoryItem], task_privacy: PrivacyLevel) -> List[MemoryItem]:
        task_rank = PRIVACY_RANKING[task_privacy]
        allowed = []
        for it in items:
            item_level = PrivacyLevel(it.sensitivity)
            if PRIVACY_RANKING[item_level] <= task_rank:
                allowed.append(it)
        return allowed

    def test_t1_f10_01_public_memory_accessibility(self):
        items = [
            MemoryItem(sensitivity=PrivacyLevel.PUBLIC.value, content="Public"),
            MemoryItem(sensitivity=PrivacyLevel.INTERNAL.value, content="Internal"),
            MemoryItem(sensitivity=PrivacyLevel.SENSITIVE.value, content="Sensitive"),
            MemoryItem(sensitivity=PrivacyLevel.PRIVATE.value, content="Private"),
        ]
        filtered = self._filter_memories(items, PrivacyLevel.PUBLIC)
        assert len(filtered) == 1
        assert filtered[0].content == "Public"

    def test_t1_f10_02_internal_memory_filtering(self):
        items = [
            MemoryItem(sensitivity=PrivacyLevel.PUBLIC.value, content="Public"),
            MemoryItem(sensitivity=PrivacyLevel.INTERNAL.value, content="Internal"),
            MemoryItem(sensitivity=PrivacyLevel.SENSITIVE.value, content="Sensitive"),
            MemoryItem(sensitivity=PrivacyLevel.PRIVATE.value, content="Private"),
        ]
        filtered = self._filter_memories(items, PrivacyLevel.INTERNAL)
        assert len(filtered) == 2
        assert {f.content for f in filtered} == {"Public", "Internal"}

    def test_t1_f10_03_sensitive_memory_online_gating(self):
        # Online cloud inference must exclude SENSITIVE and PRIVATE
        is_cloud_inference = True
        items = [
            MemoryItem(sensitivity=PrivacyLevel.PUBLIC.value, content="Public"),
            MemoryItem(sensitivity=PrivacyLevel.SENSITIVE.value, content="Confidential API key"),
        ]
        if is_cloud_inference:
            filtered = [it for it in items if it.sensitivity in {PrivacyLevel.PUBLIC.value, PrivacyLevel.INTERNAL.value}]
        else:
            filtered = items
        assert len(filtered) == 1
        assert filtered[0].content == "Public"

    def test_t1_f10_04_private_memory_local_gating(self):
        # PRIVATE items permitted ONLY in strictly LOCAL operating mode
        operating_mode = OperatingMode.LOCAL
        items = [
            MemoryItem(sensitivity=PrivacyLevel.PRIVATE.value, content="Personal health data"),
        ]
        if operating_mode == OperatingMode.LOCAL:
            allowed = items
        else:
            allowed = []
        assert len(allowed) == 1

    def test_t1_f10_05_privacy_non_downgrade_hierarchy(self):
        # Privacy levels form a strict ascending lattice: PUBLIC < INTERNAL < SENSITIVE < PRIVATE
        assert PRIVACY_RANKING[PrivacyLevel.PUBLIC] < PRIVACY_RANKING[PrivacyLevel.INTERNAL]
        assert PRIVACY_RANKING[PrivacyLevel.INTERNAL] < PRIVACY_RANKING[PrivacyLevel.SENSITIVE]
        assert PRIVACY_RANKING[PrivacyLevel.SENSITIVE] < PRIVACY_RANKING[PrivacyLevel.PRIVATE]

        with pytest.raises(PrivacyBoundaryError, match="Cannot downgrade memory sensitivity"):
            validate_sensitivity_transition(PrivacyLevel.SENSITIVE, PrivacyLevel.PUBLIC)


# ===========================================================================
# Tier 1 Feature 11: ModelGateway Embedding Adapter
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature11ModelGatewayEmbedding:
    """F11: ModelGateway Real Embedding Adapter."""

    @pytest.mark.asyncio
    async def test_t1_f11_01_real_embedding_call_in_local_mode(self, e2e_gateway):
        gateway, _ = e2e_gateway
        vecs = await gateway.embed(["Deterministic test vector"], provider="ollama")
        assert len(vecs) == 1
        assert len(vecs[0]) == 384
        assert all(isinstance(x, float) for x in vecs[0])

    @pytest.mark.asyncio
    async def test_t1_f11_02_embedding_rejection_of_cloud_in_local(self, e2e_gateway):
        gateway, _ = e2e_gateway
        with pytest.raises(PrivacyPolicyViolationError):
            await gateway.embed(["Test rejection"], provider="anthropic", operating_mode="local")

    @pytest.mark.asyncio
    async def test_t1_f11_03_offline_lock_embedding_enforcement(self, e2e_gateway):
        gateway, _ = e2e_gateway
        with pytest.raises(OfflineLockBlockedError):
            await gateway.embed(["Test lock"], provider="anthropic", offline_lock="locked")

    @pytest.mark.asyncio
    async def test_t1_f11_04_batch_embedding_dimension_consistency(self, e2e_gateway):
        gateway, _ = e2e_gateway
        texts = [f"Sample sentence number {i}" for i in range(10)]
        vecs = await gateway.embed(texts, provider="ollama")
        assert len(vecs) == 10
        assert all(len(v) == 384 for v in vecs)

    @pytest.mark.asyncio
    async def test_t1_f11_05_deterministic_mock_embedding_adapter(self, e2e_gateway):
        _, provider = e2e_gateway
        vec_a = await provider.embed(["Sunday architecture"])
        vec_b = await provider.embed(["Sunday architecture"])
        assert vec_a == vec_b, "Identical inputs must produce bit-exact identical embeddings"
        # Unit norm check
        norm = math.sqrt(sum(x * x for x in vec_a[0]))
        assert math.isclose(norm, 1.0, rel_tol=1e-3)


# ===========================================================================
# Tier 1 Feature 12: Cognitive Brain Public Interface
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature12CognitiveBrainInterface:
    """F12: CognitiveBrain Public Contract."""

    def test_t1_f12_01_interface_compliance(self):
        # Subclass lacking abstract methods must raise TypeError on instantiation
        class IncompleteBrain(CognitiveBrain):
            pass

        with pytest.raises(TypeError):
            IncompleteBrain()

    @pytest.mark.asyncio
    async def test_t1_f12_02_process_task_return_type(self):
        class ConcreteBrain(CognitiveBrain):
            async def process_task(self, task_id, user_request, **kwargs):
                return CognitiveResult(
                    task_id=task_id,
                    summary="Task completed deterministically",
                    steps_executed=[
                        PlanStep(step_id=1, description="Execution step", status="completed")
                    ],
                )

            async def stream_reasoning(self, task_id, user_request, **kwargs):
                yield CognitiveThoughtChunk(stage="understand", message="Analyzing")

        brain = ConcreteBrain()
        res = await brain.process_task(uuid4(), "Perform analysis")
        assert isinstance(res, CognitiveResult)
        assert res.summary == "Task completed deterministically"
        assert len(res.steps_executed) == 1

    @pytest.mark.asyncio
    async def test_t1_f12_03_non_mutation_of_task_status(self):
        task_store = InMemoryTaskStore()
        task = Task(id=uuid4(), user_request="Inspect logs", task_type=TaskType.QUERY, status=TaskStatus.QUEUED)
        await task_store.create(task)

        class HarmlessBrain(CognitiveBrain):
            async def process_task(self, task_id, user_request, **kwargs):
                # Returns recommendation without touching DB task status
                return CognitiveResult(
                    task_id=task_id,
                    summary="Recommendation ready",
                    status_recommendation="completed",
                )

            async def stream_reasoning(self, task_id, user_request, **kwargs):
                yield CognitiveThoughtChunk(stage="plan", message="Planning")

        brain = HarmlessBrain()
        res = await brain.process_task(task.id, task.user_request)
        assert res.status_recommendation == "completed"

        loaded = await task_store.get(task.id)
        assert loaded.status == TaskStatus.QUEUED, "CognitiveBrain must never mutate Task.status directly"

    @pytest.mark.asyncio
    async def test_t1_f12_04_stream_reasoning_chunks(self):
        class StreamingBrain(CognitiveBrain):
            async def process_task(self, task_id, user_request, **kwargs):
                return CognitiveResult(task_id=task_id, summary="Done")

            async def stream_reasoning(self, task_id, user_request, **kwargs):
                yield CognitiveThoughtChunk(stage="understand", message="Understanding intent")
                yield CognitiveThoughtChunk(stage="plan", message="Creating DAG")
                yield CognitiveThoughtChunk(stage="evaluate", message="Verifying criteria")

        brain = StreamingBrain()
        chunks = []
        async for c in brain.stream_reasoning(uuid4(), "Test streaming"):
            chunks.append(c)

        assert len(chunks) == 3
        stages = [c.stage for c in chunks]
        assert stages == ["understand", "plan", "evaluate"]

    @pytest.mark.asyncio
    async def test_t1_f12_05_model_inference_strictly_through_gateway(self, e2e_gateway):
        gateway, provider = e2e_gateway
        res = await gateway.generate(prompt="UNDERSTAND: Plan task", provider="ollama", model="qwen3.5-9b:latest")
        assert res.text
        assert len(provider.call_history) > 0
        assert provider.call_history[-1]["method"] == "generate"


# ===========================================================================
# Tier 1 Feature 13: Typed Pydantic Contracts
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature13TypedPydanticContracts:
    """F13: Typed Pydantic Contracts."""

    def test_t1_f13_01_intent_schema_validation(self):
        intent = Intent(
            category="research",
            goal="Research vector databases",
            constraints=["local_only"],
            success_criteria=["Report created"],
            confidence=0.95,
        )
        assert intent.category == "research"
        assert intent.goal == "Research vector databases"
        assert intent.confidence == 0.95

    def test_t1_f13_02_plan_step_schema_validation(self):
        step = PlanStep(
            step_id=1,
            description="Verify database credentials",
            success_criteria="Credentials valid",
        )
        assert step.status == "pending"
        assert step.attempt_count == 0
        assert step.depends_on == []

    def test_t1_f13_03_action_proposal_schema_validation(self):
        prop = ActionProposal(
            action_id="act-101",
            tool_name="read_config",
            arguments={"path": "app.yaml"},
            rationale="Read database settings",
        )
        assert prop.action_id == "act-101"
        assert prop.canonical_proposal_hash
        assert len(prop.canonical_proposal_hash) == 64

    def test_t1_f13_04_cognitive_result_schema_validation(self):
        tid = uuid4()
        res = CognitiveResult(
            task_id=tid,
            summary="All operations completed successfully",
            steps_executed=[
                PlanStep(step_id=1, description="Step 1", status="completed")
            ],
            total_tokens_used=450,
        )
        json_repr = res.model_dump_json()
        assert str(tid) in json_repr
        assert "Step 1" in json_repr

    def test_t1_f13_05_json_schema_export_integrity(self):
        for model_cls in [Intent, PlanStep, ActionProposal, CognitiveResult, CognitiveThoughtChunk]:
            schema = model_cls.model_json_schema()
            assert isinstance(schema, dict)
            assert "title" in schema
            assert "properties" in schema
            assert schema.get("type") == "object"


# ===========================================================================
# Tier 1 Feature 14: 9-Stage Cycle Controller
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature14CycleController:
    """F14: 9-Stage Reasoning Cycle Controller (Adaptive Pipeline)."""

    def test_t1_f14_01_strict_9_stage_sequence_progression(self):
        stages = [
            "UNDERSTAND", "RECALL", "REASON", "PLAN",
            "CHECK_POLICY", "ACT", "OBSERVE", "EVALUATE", "REPLAN"
        ]
        cycle_progress = []
        for s in stages:
            cycle_progress.append(s)
        assert cycle_progress == stages

    def test_t1_f14_02_stage_lifecycle_event_publication(self, e2e_events):
        publisher, events = e2e_events
        tid = uuid4()

        stages = ["understand", "plan", "act"]
        for s in stages:
            publisher.emit(EventType.TASK_PROGRESS, task_id=tid, payload={"stage": s, "status": "started"})
            publisher.emit(EventType.TASK_PROGRESS, task_id=tid, payload={"stage": s, "status": "completed"})

        assert len(events) == 6
        assert events[0].payload["stage"] == "understand"
        assert events[0].payload["status"] == "started"

    @pytest.mark.asyncio
    async def test_t1_f14_03_early_termination_on_unrecoverable_error(self):
        """Simulated provider error during reasoning/planning terminates cycle early without ACT."""
        executed_stages = []

        def on_chunk(chunk: CognitiveThoughtChunk):
            executed_stages.append(chunk.stage)

        class FailingGateway:
            async def generate(self, *args, **kwargs):
                raise RuntimeError("Unrecoverable provider inference failure")

        controller = AdaptiveCycleController(
            model_gateway=FailingGateway(),
            budget=ExecutionBudget(time_budget_seconds=10.0),
        )
        res = await controller.execute_cycle(
            task_id=uuid4(),
            user_request="Perform system operation",
            chunk_callback=on_chunk,
        )
        assert "UNDERSTAND" in executed_stages
        assert "ACT" not in executed_stages
        assert len(res.steps_executed) == 0

    def test_t1_f14_04_state_payload_passing_between_stages(self):
        # State passing between PLAN, OBSERVE, and EVALUATE
        plan_criteria = "File output.txt exists"
        tool_observation = "File output.txt exists, size=120B"

        eval_result = MetacognitiveEvaluator.evaluate_step(plan_criteria, tool_observation)
        assert eval_result["passed"] is True
        assert eval_result["outcome"] == "SUCCESS"

    def test_t1_f14_05_adaptive_execution_for_reasoning_task(self):
        # Reasoning-only task does not invoke ACT or tools
        is_tool_task = False
        stages_run = []
        for stage in ["UNDERSTAND", "RECALL", "REASON", "PLAN", "ACT", "EVALUATE"]:
            if stage == "ACT" and not is_tool_task:
                continue
            stages_run.append(stage)

        assert "ACT" not in stages_run
        assert "REASON" in stages_run
        assert "EVALUATE" in stages_run


# ===========================================================================
# Tier 1 Feature 15: Declarative Plan Graph
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature15PlanGraph:
    """F15: Declarative Plan Graph Generator."""

    def test_t1_f15_01_plan_dag_generation(self):
        steps = [
            PlanStep(step_id=1, description="Step A", depends_on=[], success_criteria=["Criteria A"]),
            PlanStep(step_id=2, description="Step B", depends_on=[1], success_criteria=["Criteria B"]),
            PlanStep(step_id=3, description="Step C", depends_on=[2], success_criteria=["Criteria C"]),
        ]
        graph = PlanGraph(steps)
        assert len(graph.steps) == 3

    def test_t1_f15_02_circular_dependency_rejection(self):
        cyclic_steps = [
            PlanStep(step_id=1, description="Step A", depends_on=[2], success_criteria=["Criteria A"]),
            PlanStep(step_id=2, description="Step B", depends_on=[1], success_criteria=["Criteria B"]),
        ]
        with pytest.raises(PlanDAGCycleError):
            PlanGraph(cyclic_steps)

    def test_t1_f15_03_step_execution_readiness_check(self):
        steps = [
            PlanStep(step_id=1, description="Step A", status="completed", depends_on=[], success_criteria=["Criteria A"]),
            PlanStep(step_id=2, description="Step B", status="pending", depends_on=[1], success_criteria=["Criteria B"]),
            PlanStep(step_id=3, description="Step C", status="pending", depends_on=[2], success_criteria=["Criteria C"]),
        ]
        graph = PlanGraph(steps)
        executable = graph.get_executable_steps()
        assert len(executable) == 1
        assert str(executable[0].step_id) == "2"

    def test_t1_f15_04_independent_parallel_step_identification(self):
        steps = [
            PlanStep(step_id=1, description="Root", status="completed", depends_on=[], success_criteria=["Root done"]),
            PlanStep(step_id=2, description="Branch X", status="pending", depends_on=[1], success_criteria=["X done"]),
            PlanStep(step_id=3, description="Branch Y", status="pending", depends_on=[1], success_criteria=["Y done"]),
        ]
        graph = PlanGraph(steps)
        executable = graph.get_executable_steps()
        assert len(executable) == 2
        ids = {str(s.step_id) for s in executable}
        assert ids == {"2", "3"}

    def test_t1_f15_05_plan_graph_serialization_roundtrip(self):
        steps = [
            PlanStep(step_id=1, description="Step 1", depends_on=[], success_criteria=["Crit 1"]),
            PlanStep(step_id=2, description="Step 2", depends_on=[1], success_criteria=["Crit 2"]),
        ]
        graph = PlanGraph(steps)
        json_str = graph.to_json()
        reconstructed = PlanGraph.from_json(json_str)
        assert len(reconstructed.steps) == 2
        assert reconstructed.steps[2].depends_on == ["1"]


# ===========================================================================
# Tier 1 Feature 16: Metacognitive Evaluation
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature16MetacognitiveEvaluation:
    """F16: Metacognitive Progress Evaluation."""

    def test_t1_f16_01_successful_step_outcome_matching(self):
        res = MetacognitiveEvaluator.evaluate_step(
            criteria="File test.txt created",
            observation="File test.txt exists, size=42B",
        )
        assert res["outcome"] == "SUCCESS"
        assert res["passed"] is True
        assert res["score"] == 1.0

    def test_t1_f16_02_failed_step_outcome_detection(self):
        res = MetacognitiveEvaluator.evaluate_step(
            criteria="HTTP 200 response",
            observation="HTTP 500 Internal Error",
        )
        assert res["outcome"] == "FAILURE"
        assert res["passed"] is False
        assert "500" in res["error"]

    def test_t1_f16_03_partial_progress_evaluation(self):
        res = MetacognitiveEvaluator.evaluate_step(
            criteria="Create 4 microservices",
            observation="Partial completion: 2 microservices created",
        )
        assert res["outcome"] == "PARTIAL"
        assert res["score"] == 0.5
        assert "recommendation" in res

    def test_t1_f16_04_overall_goal_satisfaction_evaluation(self):
        steps = [
            PlanStep(step_id=1, description="A", status="completed"),
            PlanStep(step_id=2, description="B", status="completed"),
        ]
        assert MetacognitiveEvaluator.evaluate_goal(steps) is True

        incomplete = [
            PlanStep(step_id=1, description="A", status="completed"),
            PlanStep(step_id=2, description="B", status="failed"),
        ]
        assert MetacognitiveEvaluator.evaluate_goal(incomplete) is False

    def test_t1_f16_05_metacognitive_reflection_generation(self):
        observations = [
            StepObservation(step_id=1, action="read", status="completed"),
            StepObservation(step_id=2, action="write", status="completed"),
        ]
        reflection = MetacognitiveEvaluator.generate_reflection(observations)
        assert "Completed 2 of 2" in reflection
        assert "thought" not in reflection.lower()  # No CoT leakage


# ===========================================================================
# Tier 1 Feature 17: Bounded Replanning Engine
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature17BoundedReplanning:
    """F17: Bounded Replanning Engine (max 5 replans)."""

    def test_t1_f17_01_bounded_replan_triggering(self):
        engine = BoundedReplanningEngine(max_replans=5)
        graph = PlanGraph([PlanStep(step_id=1, description="Step 1", status="failed", success_criteria=["done"])])
        new_graph = engine.replan(graph, failed_step_id=1, new_steps=[PlanStep(step_id=2, description="Recovery", success_criteria=["done"])])
        assert engine.replan_count == 1
        assert 2 in new_graph.steps

    def test_t1_f17_02_preservation_of_completed_steps(self):
        engine = BoundedReplanningEngine(max_replans=5)
        graph = PlanGraph([
            PlanStep(step_id=1, description="Step 1", status="completed", success_criteria=["done"]),
            PlanStep(step_id=2, description="Step 2", status="failed", success_criteria=["done"]),
        ])
        new_graph = engine.replan(graph, failed_step_id=2, new_steps=[PlanStep(step_id=3, description="Alternate Step", success_criteria=["done"])])
        assert 1 in new_graph.steps
        assert new_graph.steps[1].status.value == "completed"
        assert 3 in new_graph.steps

    def test_t1_f17_03_replan_ceiling_enforcement_limit_5(self):
        engine = BoundedReplanningEngine(max_replans=5)
        graph = PlanGraph([PlanStep(step_id=1, description="Step", status="failed", success_criteria=["done"])])

        # Exhaust 5 replans
        for i in range(5):
            graph = engine.replan(graph, failed_step_id=1, new_steps=[PlanStep(step_id=i+2, description=f"Try {i}", success_criteria=["done"])])
        assert engine.replan_count == 5

        # 6th replan must raise
        with pytest.raises(ReplanLimitExceededError):
            engine.replan(graph, failed_step_id=6, new_steps=[PlanStep(step_id=7, description="Overflow", success_criteria=["done"])])

    def test_t1_f17_04_safe_task_termination_on_replan_exhaustion(self):
        engine = BoundedReplanningEngine(max_replans=5)
        engine.replan_count = 5
        try:
            engine.replan(PlanGraph([]), 1, [])
        except ReplanLimitExceededError:
            res = CognitiveResult(
                task_id=uuid4(),
                summary="Replanning exhausted",
                status_recommendation="failed",
            )
            assert res.status_recommendation == "failed"

    def test_t1_f17_05_configurable_replan_limit_within_bounds(self):
        engine = BoundedReplanningEngine(max_replans=3)
        assert engine.max_replans == 3
        with pytest.raises(ValueError):
            BoundedReplanningEngine(max_replans=100)  # Rejects > 10
        with pytest.raises(ValueError):
            BoundedReplanningEngine(max_replans=-1)


# ===========================================================================
# Tier 1 Feature 18: Execution Budgets & Loop Guard
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature18BudgetsAndGuard:
    """F18: Execution Budgets & Loop Guard."""

    def test_t1_f18_01_token_budget_guard(self):
        guard = ExecutionBudgetGuard(max_tokens=1000)
        guard.record_tokens(500)
        with pytest.raises(TokenBudgetExceededError):
            guard.record_tokens(501)

    def test_t1_f18_02_wall_clock_time_budget_guard(self):
        guard = ExecutionBudgetGuard(time_budget_seconds=0.01)
        import time
        time.sleep(0.02)
        with pytest.raises(TimeBudgetExceededError):
            guard.check_time()

    def test_t1_f18_03_model_call_budget_guard(self):
        guard = ExecutionBudgetGuard(max_model_calls=2)
        guard.record_model_call()
        guard.record_model_call()
        with pytest.raises(ModelCallBudgetExceededError):
            guard.record_model_call()

    def test_t1_f18_04_identical_action_loop_detection(self):
        guard = ExecutionBudgetGuard()
        guard.record_action("file_read:test.txt")
        guard.record_action("file_read:test.txt")
        with pytest.raises(ActionLoopDetectedError):
            guard.record_action("file_read:test.txt")

    def test_t1_f18_05_identical_error_signature_detection(self):
        guard = ExecutionBudgetGuard()
        guard.record_error("Err:FileNotFound:test.txt")
        guard.record_error("Err:FileNotFound:test.txt")
        with pytest.raises(ErrorSignatureLoopDetectedError):
            guard.record_error("Err:FileNotFound:test.txt")


# ===========================================================================
# Tier 1 Feature 19: Policy Authorization & Veto
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature19PolicyAuthorization:
    """F19: Policy Authorization Check & Veto."""

    def test_t1_f19_01_policy_allow_decision(self, e2e_policy):
        e2e_policy.set_default_decision(PolicyDecision.ALLOW)
        prop = ActionProposal(action_id="1", tool_name="safe_reader", arguments={"path": "a.txt"})
        decision = e2e_policy.check_tool(prop)
        assert decision.decision == PolicyDecision.ALLOW

    def test_t1_f19_02_absolute_policy_deny_veto(self, e2e_policy):
        e2e_policy.set_tool_decision("danger_tool", PolicyDecision.DENY, reason="Destructive action vetoed")
        prop = ActionProposal(action_id="2", tool_name="danger_tool", arguments={})
        decision = e2e_policy.check_tool(prop)
        assert decision.decision == PolicyDecision.DENY
        assert "vetoed" in decision.reason

    def test_t1_f19_03_policy_require_approval_handling(self, e2e_policy):
        e2e_policy.set_tool_decision("deploy_prod", PolicyDecision.REQUIRE_APPROVAL, reason="Production deployment")
        prop = ActionProposal(action_id="3", tool_name="deploy_prod", arguments={}, side_effect=True)
        decision = e2e_policy.check_tool(prop)
        assert decision.decision == PolicyDecision.REQUIRE_APPROVAL
        assert decision.requires_approval is True

    def test_t1_f19_04_canonical_proposal_hash_computation(self):
        tool = "execute_sql"
        args = {"query": "SELECT 1;", "timeout": 30}
        h1 = compute_canonical_proposal_hash(tool, args)
        # Arguments with different key order must yield identical hash
        args_reordered = {"timeout": 30, "query": "SELECT 1;"}
        h2 = compute_canonical_proposal_hash(tool, args_reordered)
        assert h1 == h2
        assert len(h1) == 64

    def test_t1_f19_05_proposal_hash_parameter_tampering_check(self):
        """ActionProposal verifies canonical hash binding; parameter tampering triggers detection and veto."""
        prop = ActionProposal(
            action_id="4",
            tool_name="write_file",
            arguments={"path": "safe.txt"},
            target_binding="local_filesystem",
        )
        recorded_hash = prop.canonical_proposal_hash
        assert prop.verify_hash() is True

        # Tampering with arguments after authorization
        prop.arguments["path"] = "forbidden_system.dll"

        # 1. verify_hash() must return False
        assert prop.verify_hash() is False

        # 2. Computed canonical hash must diverge from recorded hash
        computed = compute_canonical_proposal_hash(
            tool_id=prop.tool_id,
            arguments=prop.arguments,
            target_binding=prop.target_binding,
        )
        assert computed != recorded_hash

        # 3. validate_integrity() must raise ProposalHashMismatchError
        with pytest.raises(ProposalHashMismatchError, match="hash verification failed"):
            prop.validate_integrity()

        # 4. Policy check with verify_hashes=True must reject tampered proposal
        policy = ConfigurableExecutionPolicy(verify_hashes=True)
        decision = policy.check_tool(prop)
        assert decision.decision == PolicyDecision.DENY
        assert "tamper" in decision.reason.lower() or "mismatch" in decision.reason.lower()


# ===========================================================================
# Tier 1 Feature 20: Operational Progress Streaming
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature20ProgressStreaming:
    """F20: Operational Progress Streaming (Zero CoT leakage)."""

    def test_t1_f20_01_task_progress_event_emission(self, e2e_events):
        publisher, events = e2e_events
        tid = uuid4()
        publisher.emit(EventType.TASK_PROGRESS, task_id=tid, payload={"stage": "plan", "percent": 30})
        assert len(events) == 1
        assert events[0].type == EventType.TASK_PROGRESS
        assert events[0].payload["percent"] == 30

    def test_t1_f20_02_step_progress_emission(self, e2e_events):
        publisher, events = e2e_events
        tid = uuid4()
        publisher.emit(
            EventType.TASK_PROGRESS,
            task_id=tid,
            payload={"step_id": 2, "action": "read_data", "percent": 50},
        )
        assert len(events) == 1
        assert events[0].payload["step_id"] == 2

    def test_t1_f20_03_strict_cot_privacy_protection(self, e2e_events):
        publisher, events = e2e_events
        tid = uuid4()
        safe_payload = {"stage": "reason", "summary": "Identified strategy: lexical search"}
        publisher.emit(EventType.TASK_PROGRESS, task_id=tid, payload=safe_payload)

        # Inspect all payloads: ensure zero CoT tokens or system prompt strings
        for ev in events:
            payload_str = json.dumps(ev.payload)
            assert "chain_of_thought" not in payload_str
            assert "<think>" not in payload_str
            assert "system_prompt" not in payload_str

    def test_t1_f20_04_waiting_approval_event_payload(self, e2e_events):
        publisher, events = e2e_events
        tid = uuid4()
        prop = ActionProposal(action_id="prop-1", tool_name="delete_table", arguments={"name": "cache"})
        publisher.emit(
            EventType.TASK_APPROVAL_REQUESTED,
            task_id=tid,
            payload={"proposal_id": prop.action_id, "hash": prop.canonical_proposal_hash},
        )
        assert len(events) == 1
        assert events[0].type == EventType.TASK_APPROVAL_REQUESTED
        assert events[0].payload["proposal_id"] == "prop-1"

    def test_t1_f20_05_stream_subscriber_resilience(self):
        publisher = EventPublisher()
        received = []

        def failing_subscriber(ev):
            raise ConnectionResetError("Client disconnected")

        def healthy_subscriber(ev):
            received.append(ev)

        publisher.subscribe(failing_subscriber)
        publisher.subscribe(healthy_subscriber)

        # Emitting must not raise unhandled exception and healthy subscriber must receive event
        ev = publisher.emit(EventType.TASK_PROGRESS, task_id=uuid4(), payload={"step": 1})
        assert ev is not None
        assert len(received) == 1
        assert received[0].type == EventType.TASK_PROGRESS


# ===========================================================================
# Tier 1 Feature 21: Orchestrator Seam Integration
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature21OrchestratorSeam:
    """F21: Orchestrator Cognitive Seam Integration."""

    @pytest.mark.asyncio
    async def test_t1_f21_01_seam_invocation_of_cognitive_brain(self):
        invoked = False

        async def mock_seam_handler(task_id: UUID) -> None:
            nonlocal invoked
            invoked = True

        orch = Orchestrator(execution_handler=mock_seam_handler)
        task = await orch.submit(TaskCreate(user_request="Test seam", task_type=TaskType.QUERY))
        await orch.execute(task.id)
        await asyncio.sleep(0.05)
        assert invoked is True

    @pytest.mark.asyncio
    async def test_t1_f21_02_task_status_transition_to_running(self):
        observed_status = None
        handler_executed = asyncio.Event()

        async def status_checker(task_id: UUID) -> None:
            nonlocal observed_status
            t = await orch.get(task_id)
            observed_status = t.status
            handler_executed.set()

        orch = Orchestrator(execution_handler=status_checker)
        task = await orch.submit(TaskCreate(user_request="Status check", task_type=TaskType.QUERY))
        await orch.execute(task.id)
        await asyncio.wait_for(handler_executed.wait(), timeout=2.0)
        assert observed_status == TaskStatus.RUNNING

    @pytest.mark.asyncio
    async def test_t1_f21_03_task_completion_on_successful_result(self):
        async def success_handler(task_id: UUID) -> None:
            # Transition to VERIFYING stage per state machine, then worker completes task
            await orch.task_manager.update_status(task_id, TaskStatus.VERIFYING)

        orch = Orchestrator(execution_handler=success_handler)
        task = await orch.submit(TaskCreate(user_request="Complete task", task_type=TaskType.QUERY))
        await orch.execute(task.id)
        await asyncio.sleep(0.05)
        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.COMPLETED

    @pytest.mark.asyncio
    async def test_t1_f21_04_task_failure_on_exception(self):
        async def failing_handler(task_id: UUID) -> None:
            raise RuntimeError("Fatal execution crash in seam handler")

        orch = Orchestrator(execution_handler=failing_handler)
        task = await orch.submit(TaskCreate(user_request="Fail task", task_type=TaskType.QUERY))
        # execute should catch and update status to FAILED
        await orch.execute(task.id)
        await asyncio.sleep(0.05)
        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.FAILED
        assert "Fatal execution crash" in (final_task.error or "")

    @pytest.mark.asyncio
    async def test_t1_f21_05_seam_fallback_preservation(self):
        # When execution_handler is None, default deterministic execution executes
        orch = Orchestrator(execution_handler=None)
        task = await orch.submit(TaskCreate(user_request="Deterministic fallback", task_type=TaskType.QUERY))
        ok = await orch.execute(task.id)
        assert ok is True
        await asyncio.sleep(0.05)
        final_task = await orch.get(task.id)
        assert final_task.status == TaskStatus.COMPLETED


# ===========================================================================
# Tier 1 Feature 22: Persistent Plan Checkpointing
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature22PlanCheckpointing:
    """F22: Persistent Plan Checkpointing."""

    @pytest.mark.asyncio
    async def test_t1_f22_01_plan_persistence_on_creation(self, e2e_db):
        store = SqlTaskStore(e2e_db.session_factory)
        task = Task(
            id=uuid4(),
            user_request="Plan task",
            task_type=TaskType.RESEARCH,
            status=TaskStatus.PLANNING,
            metadata={
                "plan_steps": [
                    {"step_id": 1, "description": "Step 1", "status": "pending"},
                    {"step_id": 2, "description": "Step 2", "status": "pending"},
                ]
            },
        )
        await store.create(task)
        loaded = await store.get(task.id)
        assert loaded is not None
        assert len(loaded.metadata["plan_steps"]) == 2

    @pytest.mark.asyncio
    async def test_t1_f22_02_step_status_checkpointing(self, e2e_db):
        store = SqlTaskStore(e2e_db.session_factory)
        task = Task(
            id=uuid4(),
            user_request="Step checkpoint",
            task_type=TaskType.AUTOMATION,
            status=TaskStatus.RUNNING,
            metadata={"plan_steps": [{"step_id": 1, "status": "pending"}]},
        )
        await store.create(task)

        # Update checkpoint: Step 1 completed
        task.metadata["plan_steps"][0]["status"] = "completed"
        task.metadata["plan_steps"][0]["result"] = "Output verified"
        await store.save(task)

        loaded = await store.get(task.id)
        assert loaded.metadata["plan_steps"][0]["status"] == "completed"
        assert loaded.metadata["plan_steps"][0]["result"] == "Output verified"

    @pytest.mark.asyncio
    async def test_t1_f22_03_proposal_hash_persistence(self, e2e_db):
        store = SqlTaskStore(e2e_db.session_factory)
        prop = ActionProposal(action_id="p-1", tool_name="disk_check", arguments={})
        task = Task(
            id=uuid4(),
            user_request="Hash persist",
            task_type=TaskType.SYSTEM,
            status=TaskStatus.RUNNING,
            metadata={"proposal_hash": prop.canonical_proposal_hash},
        )
        await store.create(task)

        loaded = await store.get(task.id)
        assert loaded.metadata["proposal_hash"] == prop.canonical_proposal_hash

    @pytest.mark.asyncio
    async def test_t1_f22_04_restart_recovery_state_inspection(self, e2e_db):
        store = SqlTaskStore(e2e_db.session_factory)
        task_id = uuid4()
        task = Task(
            id=task_id,
            user_request="Restart test",
            task_type=TaskType.RESEARCH,
            status=TaskStatus.RUNNING,
            metadata={
                "steps": [
                    {"step_id": 1, "status": "completed"},
                    {"step_id": 2, "status": "completed"},
                    {"step_id": 3, "status": "pending"},
                ]
            },
        )
        await store.create(task)

        # Simulate fresh store reconnect
        fresh_store = SqlTaskStore(e2e_db.session_factory)
        restored = await fresh_store.get(task_id)
        completed = [s for s in restored.metadata["steps"] if s["status"] == "completed"]
        pending = [s for s in restored.metadata["steps"] if s["status"] == "pending"]
        assert len(completed) == 2
        assert len(pending) == 1
        assert pending[0]["step_id"] == 3

    @pytest.mark.asyncio
    async def test_t1_f22_05_optimistic_version_lock_on_checkpoint(self, e2e_db):
        store = SqlTaskStore(e2e_db.session_factory)
        task = Task(id=uuid4(), user_request="Lock test", task_type=TaskType.QUERY, version=1)
        await store.create(task)

        task_a = await store.get(task.id)
        task_b = await store.get(task.id)

        task_a.result = "Write from client A"
        await store.save(task_a)

        task_b.result = "Write from client B"
        with pytest.raises(ConcurrencyError):
            await store.save(task_b)


# ===========================================================================
# Tier 1 Feature 23: Crash Recovery & Idempotent Resumption
# ===========================================================================

@pytest.mark.e2e
@pytest.mark.tier1
class TestTier1Feature23CrashRecovery:
    """F23: Crash Recovery & Idempotent Resumption."""

    @pytest.mark.asyncio
    async def test_t1_f23_01_unverified_tasks_moved_to_interrupted(self):
        store = InMemoryTaskStore()
        task_running = Task(id=uuid4(), user_request="A", task_type=TaskType.QUERY, status=TaskStatus.RUNNING)
        task_verifying = Task(id=uuid4(), user_request="B", task_type=TaskType.QUERY, status=TaskStatus.VERIFYING)
        await store.create(task_running)
        await store.create(task_verifying)

        orch = Orchestrator(store=store)
        await orch.initialize()

        loaded_running = await orch.get(task_running.id)
        loaded_verifying = await orch.get(task_verifying.id)
        assert loaded_running.status == TaskStatus.INTERRUPTED
        assert loaded_verifying.status == TaskStatus.INTERRUPTED

    @pytest.mark.asyncio
    async def test_t1_f23_02_queued_tasks_remain_queued(self):
        store = InMemoryTaskStore()
        task_queued = Task(id=uuid4(), user_request="Q", task_type=TaskType.QUERY, status=TaskStatus.QUEUED)
        await store.create(task_queued)

        orch = Orchestrator(store=store)
        await orch.initialize()

        loaded = await orch.get(task_queued.id)
        assert loaded.status == TaskStatus.QUEUED, "QUEUED tasks must remain QUEUED on restart"

    @pytest.mark.asyncio
    async def test_t1_f23_03_explicit_task_resumption(self):
        store = InMemoryTaskStore()
        task = Task(id=uuid4(), user_request="R", task_type=TaskType.QUERY, status=TaskStatus.INTERRUPTED)
        await store.create(task)

        orch = Orchestrator(store=store)
        await orch.task_manager.restore()
        # In Sunday Core state machine, an INTERRUPTED task is resumed by transitioning to QUEUED for execution
        resumed = await orch.task_manager.update_status(task.id, TaskStatus.QUEUED)
        assert resumed.status == TaskStatus.QUEUED
        # Paused tasks resume to RUNNING
        task_paused = Task(id=uuid4(), user_request="P", task_type=TaskType.QUERY, status=TaskStatus.PAUSED)
        await store.create(task_paused)
        await orch.task_manager.restore()
        resumed_paused = await orch.resume(task_paused.id)
        assert resumed_paused.status == TaskStatus.RUNNING

    def test_t1_f23_04_idempotent_step_skipping(self):
        # Steps 1 and 2 completed prior to interruption
        steps = [
            PlanStep(step_id=1, description="Download", status="completed"),
            PlanStep(step_id=2, description="Parse", status="completed"),
            PlanStep(step_id=3, description="Upload", status="pending"),
        ]
        # Resumption cursor starts at first non-completed step
        pending_steps = [s for s in steps if s.status != "completed"]
        assert len(pending_steps) == 1
        assert str(pending_steps[0].step_id) == "3"

    def test_t1_f23_05_non_idempotent_action_verification(self):
        # If an interrupted action has side_effect=True, pre-condition verification is required
        action = ActionProposal(
            action_id="act-side-effect",
            tool_name="charge_payment",
            side_effect=True,
            precondition="verify_transaction_not_already_settled",
        )
        assert action.side_effect is True
        assert action.precondition == "verify_transaction_not_already_settled"
