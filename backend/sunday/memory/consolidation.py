"""Memory Consolidation, Contradiction Handling, and Associative Project Recall.

Operates on the existing PostgreSQL/SQLite memory_items and memory_relations tables:
- Semantic/lexical deduplication (reinforces existing memories instead of duplicating).
- Contradiction detection & resolution (never silently overwrites explicit high-confidence
  preferences with uncertain inferences; archives superseded memories while preserving history).
- Associative project linking & unfinished-goal awareness.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple, Union
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sunday.intelligence.task_classifier import PrivacyLevel
from sunday.memory.extraction import ConversationalMemoryCandidate, extract_entities_regex
from sunday.memory.knowledge_graph import extract_knowledge_triples
from sunday.memory.models import MemoryItem, MemoryRelation, MemoryStatus, MemoryType
from sunday.memory.privacy import get_allowed_sensitivities
from sunday.memory.ranking import tokenize
from sunday.memory.repository import SqlMemoryRepository

logger = logging.getLogger("sunday.memory.consolidation")

_OPPOSING_PAIRS: List[Tuple[set[str], set[str]]] = [
    ({"concise", "direct", "brief", "short"}, {"detailed", "verbose", "long", "exhaustive"}),
    ({"local", "offline"}, {"online", "cloud"}),
    ({"step", "steps"}, {"summary", "high-level"}),
    ({"dark", "night"}, {"light", "day"}),
    ({"enable", "enabled", "allow", "on"}, {"disable", "disabled", "block", "off"}),
    ({"auto", "automatic", "autonomous"}, {"manual", "restricted"}),
    ({"always", "every"}, {"never", "none"}),
]


def _jaccard(a: Sequence[str], b: Sequence[str]) -> float:
    sa, sb = set(a), set(b)
    if not sa or not sb:
        return 0.0
    return len(sa & sb) / len(sa | sb)


def _extract_title_prefix(text: str) -> Optional[str]:
    clean = (text or "").replace("**", "").strip()
    if ":" not in clean:
        return None
    pfx = clean.split(":", 1)[0].strip().lower()
    if not pfx or len(pfx) > 40:
        return None
    generic = {
        "user fact", "user preference", "user communication preference",
        "user correction/feedback", "user goal", "temporary context",
        "project context", "milestone/resolution", "user", "sunday",
    }
    return None if pfx in generic else pfx


def _is_contradictory(new_text: str, old_text: str) -> bool:
    nt = set(tokenize(new_text))
    ot = set(tokenize(old_text))
    if not nt or not ot:
        return False
    # Never treat two different named components/subjects as mutually contradictory
    np = _extract_title_prefix(new_text)
    op = _extract_title_prefix(old_text)
    if np and op and np != op:
        return False
    # Check exclusive opposing-pair contradictions (if text covers both sides, e.g. hybrid cloud+local, it is not exclusive/opposing)
    if _jaccard(list(nt), list(ot)) >= 0.20:
        for left, right in _OPPOSING_PAIRS:
            new_left = bool(nt & left) and not bool(nt & right)
            new_right = bool(nt & right) and not bool(nt & left)
            old_left = bool(ot & left) and not bool(ot & right)
            old_right = bool(ot & right) and not bool(ot & left)
            if (new_left and old_right) or (new_right and old_left):
                return True
    if ("don't" in new_text.lower() or "never" in new_text.lower() or "stop" in new_text.lower()) and _jaccard(list(nt), list(ot)) >= 0.35:
        return True
    new_low = new_text.lower()
    if any(cue in new_low for cue in ("switched to", "changed to", "instead of", "no longer")) and _jaccard(list(nt), list(ot)) >= 0.25:
        return True
    return False


class MemoryConsolidator:
    """Consolidates, deduplicates, links, and summarizes memories in SQL."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        repo: SqlMemoryRepository,
    ) -> None:
        self.session_factory = session_factory
        self.repo = repo

    async def ingest_candidate(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        candidate: ConversationalMemoryCandidate,
        conversation_id: Optional[str] = None,
        message_id: Optional[str] = None,
        retention_days: int = 90,
    ) -> Optional[MemoryItem]:
        """Deduplicate, check contradictions, link projects, and store/update MemoryItem."""
        acc, own = str(account_id), str(owner_id)
        cand_tokens = tokenize(candidate.content)
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)

        async with self.session_factory() as session:
            stmt = (
                select(MemoryItem)
                .where(
                    MemoryItem.account_id == acc,
                    MemoryItem.owner_id == own,
                    MemoryItem.status == MemoryStatus.ACTIVE.value,
                    or_(
                        MemoryItem.expires_at.is_(None),
                        MemoryItem.expires_at > now_naive,
                    ),
                )
                .order_by(MemoryItem.updated_at.desc())
                .limit(150)
            )
            res = await session.execute(stmt)
            existing_items = list(res.scalars().all())

        cand_prefix = _extract_title_prefix(candidate.content)

        # 1. Check for semantic/lexical duplicate or contradiction
        contradictions: List[MemoryItem] = []
        for existing in existing_items:
            existing_prefix = _extract_title_prefix(existing.content)
            if cand_prefix and existing_prefix and cand_prefix != existing_prefix:
                continue

            existing_tokens = tokenize(existing.content)
            sim = _jaccard(cand_tokens, existing_tokens)

            # Duplicate reinforcement (only before contradictions are collected)
            if (
                not contradictions
                and sim >= 0.72
                and existing.memory_type == candidate.memory_type
                and not _is_contradictory(candidate.content, existing.content)
            ):
                new_conf = min(0.99, max(existing.confidence, candidate.confidence) + 0.03)
                new_imp = min(0.99, max(existing.importance, candidate.importance) + 0.02)
                updated = await self.repo.update(
                    account_id=acc,
                    owner_id=own,
                    memory_id=existing.id,
                    expected_version=existing.version,
                    confidence=new_conf,
                    importance=new_imp,
                )
                return updated

            # Contradiction handling on same category (especially preferences)
            if existing.memory_type == candidate.memory_type and _is_contradictory(candidate.content, existing.content):
                # Rule: never silently replace an explicit preference with an uncertain inference
                if existing.confidence >= 0.85 and not candidate.is_explicit and candidate.confidence < 0.85:
                    logger.info(
                        "Preserving explicit memory %s over uncertain inference (conf=%.2f)",
                        existing.id,
                        candidate.confidence,
                    )
                    return existing
                contradictions.append(existing)

        if contradictions:
            expires_at = (
                datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=12)
                if candidate.is_temporary
                else datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=retention_days)
            )
            kg_info = extract_knowledge_triples(
                candidate.content,
                memory_type=candidate.memory_type,
                project_tag=candidate.project_tag,
                profile_bucket=candidate.profile_bucket,
            )
            superseded_ids = [c.id for c in contradictions]
            meta = {
                "conversation_id": conversation_id,
                "message_id": message_id,
                "evidence": candidate.evidence,
                "supersedes": superseded_ids[0],
                "supersedes_all": superseded_ids,
                "is_correction": candidate.is_correction,
                "resolves_topic": candidate.resolves_topic,
                "profile_bucket": candidate.profile_bucket,
                "entities": kg_info.get("entities", []),
                "triples": kg_info.get("triples", []),
                "hub_key": kg_info.get("hub_key"),
                "filter_category": kg_info.get("filter_category"),
            }
            new_item = await self.repo.store(
                account_id=acc,
                owner_id=own,
                memory_type=candidate.memory_type,
                content=candidate.content,
                confidence=candidate.confidence,
                importance=candidate.importance,
                sensitivity="internal",
                source_type="conversation",
                source_id=conversation_id,
                expires_at=expires_at,
            )
            await self._set_extra_fields(new_item.id, candidate.project_tag, meta)
            for old_item in contradictions:
                await self.repo.update(
                    account_id=acc,
                    owner_id=own,
                    memory_id=old_item.id,
                    expected_version=old_item.version,
                    status=MemoryStatus.ARCHIVED.value,
                )
                await self._link_relation(new_item.id, "supersedes", old_item.id, confidence=candidate.confidence)
            return new_item

        # 2. Store fresh memory with Cognee entities & knowledge triples
        expires_at = (
            datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(hours=12)
            if candidate.is_temporary
            else datetime.now(timezone.utc).replace(tzinfo=None) + timedelta(days=retention_days)
        )
        kg_info = extract_knowledge_triples(
            candidate.content,
            memory_type=candidate.memory_type,
            project_tag=candidate.project_tag,
            profile_bucket=candidate.profile_bucket,
        )
        meta = {
            "conversation_id": conversation_id,
            "message_id": message_id,
            "evidence": candidate.evidence,
            "is_correction": candidate.is_correction,
            "resolves_topic": candidate.resolves_topic,
            "profile_bucket": candidate.profile_bucket,
            "entities": kg_info.get("entities", []),
            "triples": kg_info.get("triples", []),
            "hub_key": kg_info.get("hub_key"),
            "filter_category": kg_info.get("filter_category"),
        }
        stored = await self.repo.store(
            account_id=acc,
            owner_id=own,
            memory_type=candidate.memory_type,
            content=candidate.content,
            confidence=candidate.confidence,
            importance=candidate.importance,
            sensitivity="internal",
            source_type="conversation",
            source_id=conversation_id,
            expires_at=expires_at,
        )
        await self._set_extra_fields(stored.id, candidate.project_tag, meta)

        # 3. Link related project memories, explicit triple component targets & shared entities
        cand_entities = {e.lower() for e in kg_info.get("entities") or []}
        title_to_existing: Dict[str, MemoryItem] = {}
        for ex in existing_items:
            c_clean = (ex.content or "").replace("**", "").strip()
            if ":" in c_clean:
                t_key = c_clean.split(":", 1)[0].strip().lower()
                if t_key and t_key not in title_to_existing:
                    title_to_existing[t_key] = ex

        links_made = 0
        for tr in kg_info.get("triples") or []:
            s_low = str(tr.get("subject", "")).strip().lower()
            o_low = str(tr.get("object", "")).strip().lower()
            p_low = str(tr.get("predicate", "relates_to")).strip().lower()[:48]
            s_node = title_to_existing.get(s_low)
            o_node = title_to_existing.get(o_low)
            if s_node and o_node and s_node.id != o_node.id:
                await self._link_relation(s_node.id, p_low, o_node.id, confidence=0.95)
                links_made += 1
            elif o_node and o_node.id != stored.id:
                await self._link_relation(stored.id, p_low, o_node.id, confidence=0.90)
                links_made += 1

        for existing in existing_items[:35]:
            if existing.id == stored.id:
                continue
            if cand_entities:
                peer_entities = {e.lower() for e in extract_entities_regex(existing.content)}
                if cand_entities & peer_entities:
                    await self._link_relation(stored.id, "shares_entity", existing.id, confidence=0.82)
                    links_made += 1
            elif candidate.project_tag and (
                existing.project_tag == candidate.project_tag
                or candidate.project_tag.lower() in existing.content.lower()
            ):
                rel_type = (
                    "resolves"
                    if candidate.resolves_topic and _jaccard(tokenize(candidate.resolves_topic), tokenize(existing.content)) >= 0.2
                    else "part_of_project"
                )
                await self._link_relation(stored.id, rel_type, existing.id, confidence=0.88)
                links_made += 1
            if links_made >= 5:
                break

        return stored

    async def _set_extra_fields(
        self,
        memory_id: str,
        project_tag: Optional[str],
        metadata: Dict[str, Any],
    ) -> None:
        async with self.session_factory() as session:
            stmt = select(MemoryItem).where(MemoryItem.id == str(memory_id))
            res = await session.execute(stmt)
            row = res.scalar_one_or_none()
            if row is not None:
                row.project_tag = project_tag
                row.metadata_json = json.dumps(metadata)
                await session.commit()

    async def _link_relation(
        self,
        source_id: str,
        relation_type: str,
        target_id: str,
        confidence: float = 0.85,
    ) -> None:
        if source_id == target_id:
            return
        async with self.session_factory() as session:
            existing_stmt = select(MemoryRelation).where(
                MemoryRelation.source_memory_id == source_id,
                MemoryRelation.relation_type == relation_type,
                MemoryRelation.target_memory_id == target_id,
            )
            res = await session.execute(existing_stmt)
            if res.scalar_one_or_none() is not None:
                return
            session.add(
                MemoryRelation(
                    source_memory_id=source_id,
                    relation_type=relation_type,
                    target_memory_id=target_id,
                    confidence=confidence,
                )
            )
            await session.commit()

    async def get_project_summaries_and_unfinished_goals(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        is_online_model: bool = False,
        task_privacy: Union[PrivacyLevel, str] = PrivacyLevel.INTERNAL,
    ) -> Dict[str, Any]:
        """Consolidate privacy-filtered project memories into concise summaries and unresolved goals."""
        acc, own = str(account_id), str(owner_id)
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        allowed_sensitivities = get_allowed_sensitivities(
            task_privacy=task_privacy,
            is_online_model=is_online_model,
        )
        async with self.session_factory() as session:
            stmt = (
                select(MemoryItem)
                .where(
                    MemoryItem.account_id == acc,
                    MemoryItem.owner_id == own,
                    MemoryItem.status == MemoryStatus.ACTIVE.value,
                    MemoryItem.sensitivity.in_(allowed_sensitivities),
                    or_(
                        MemoryItem.expires_at.is_(None),
                        MemoryItem.expires_at > now_naive,
                    ),
                )
                .order_by(MemoryItem.updated_at.desc())
                .limit(120)
            )
            res = await session.execute(stmt)
            items = list(res.scalars().all())

            resolved_targets: set[str] = set()
            if items:
                item_ids = [i.id for i in items]
                rel_stmt = select(MemoryRelation).where(
                    MemoryRelation.relation_type == "resolves",
                    MemoryRelation.target_memory_id.in_(item_ids),
                )
                rel_res = await session.execute(rel_stmt)
                resolved_targets = {r.target_memory_id for r in rel_res.scalars().all()}

        projects: Dict[str, List[str]] = {}
        unfinished_goals: List[str] = []

        for item in items:
            if item.project_tag:
                projects.setdefault(item.project_tag, []).append(item.content)
            if item.id not in resolved_targets and (
                item.memory_type == MemoryType.WORKING.value
                or any(k in item.content.lower() for k in ("goal:", "working on", "investigating", "issue", "todo", "plan to"))
            ):
                if "temporary context:" not in item.content.lower():
                    unfinished_goals.append(item.content)

        summaries = {
            proj: f"{proj} ({len(entries)} notes): " + " | ".join(e[:120] for e in entries[:3])
            for proj, entries in projects.items()
        }
        return {
            "project_summaries": summaries,
            "unfinished_goals": unfinished_goals[:5],
        }

    async def prune_redundant_and_stale(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        similarity_threshold: float = 0.80,
        dry_run: bool = False,
    ) -> Dict[str, int]:
        """Archive expired memories and redundant near-duplicates while keeping highest-confidence items."""
        acc, own = str(account_id), str(owner_id)
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
        expired_archived = 0
        duplicates_archived = 0
        active_remaining = 0

        async with self.session_factory() as session:
            stmt = (
                select(MemoryItem)
                .where(
                    MemoryItem.account_id == acc,
                    MemoryItem.owner_id == own,
                    MemoryItem.status == MemoryStatus.ACTIVE.value,
                )
            )
            items = list((await session.execute(stmt)).scalars().all())

            non_expired: List[MemoryItem] = []
            for item in items:
                if item.expires_at is not None and item.expires_at <= now_naive:
                    expired_archived += 1
                    if not dry_run:
                        item.status = MemoryStatus.ARCHIVED.value
                        item.updated_at = now_naive
                else:
                    non_expired.append(item)

            by_type: Dict[str, List[MemoryItem]] = {}
            for item in non_expired:
                by_type.setdefault(str(item.memory_type), []).append(item)

            for group in by_type.values():
                group.sort(
                    key=lambda x: (
                        float(x.confidence or 0.0),
                        float(x.importance or 0.0),
                        x.updated_at or now_naive,
                    ),
                    reverse=True,
                )
                kept: List[Tuple[Optional[str], List[str], str]] = []
                for item in group:
                    pfx = _extract_title_prefix(item.content)
                    toks = tokenize(item.content)
                    is_dup = False
                    for k_pfx, k_toks, k_content in kept:
                        if pfx and k_pfx and pfx != k_pfx:
                            continue
                        if _jaccard(toks, k_toks) >= similarity_threshold and not _is_contradictory(
                            item.content, k_content
                        ):
                            is_dup = True
                            break
                    if is_dup:
                        duplicates_archived += 1
                        if not dry_run:
                            item.status = MemoryStatus.ARCHIVED.value
                            item.updated_at = now_naive
                    else:
                        kept.append((pfx, toks, item.content))
                        active_remaining += 1

            if not dry_run and (expired_archived > 0 or duplicates_archived > 0):
                await session.commit()

        return {
            "expired_archived": expired_archived,
            "duplicates_archived": duplicates_archived,
            "active_remaining": active_remaining,
        }
