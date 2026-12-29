"""Production bridge connecting CognitiveBrain and /conversation/stream to
SqlMemoryRepository, HybridRetriever, PersonalProfileService, MemoryConsolidator,
and EmotionalIntelligenceEngine.
"""

from __future__ import annotations

from datetime import datetime, timezone
import asyncio
import hashlib
import json
import logging
import re
import time
from typing import Any, Dict, List, Optional, Union
from uuid import NAMESPACE_URL, UUID, uuid4, uuid5

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sunday.cognition.emotional_intelligence import EmotionalAssessment, EmotionalIntelligenceEngine
from sunday.db.models import Conversation, Message
from sunday.intelligence.task_classifier import PrivacyLevel
from sunday.memory.consolidation import MemoryConsolidator
from sunday.memory.extraction import extract_conversational_memories
from sunday.memory.knowledge_graph import KnowledgeGraphEngine, extract_knowledge_triples
from sunday.memory.models import MemoryItem, MemoryStatus, MemoryType
from sunday.memory.personal_profile import (
    PersonalProfile,
    PersonalProfileService,
    is_architecture_noise,
    sanitize_profile,
)
from sunday.memory.privacy import detect_sensitive_content, get_allowed_sensitivities, sanitize_memory_text
from sunday.memory.repository import SqlMemoryRepository
from sunday.memory.retrieval import HybridRetriever, MemoryProvenance, RecalledMemoryItem

logger = logging.getLogger("sunday.memory.bridge")

_INLINE_MEMORY_EDIT_RE = re.compile(
    r"<memory_edit\s+([^>]*?)/?>(?:</memory_edit>)?",
    re.IGNORECASE | re.DOTALL,
)
_ATTR_RE = re.compile(r'([a-zA-Z_][a-zA-Z0-9_]*)\s*=\s*(?:"([^"]*)"|\'([^\']*)\')')

_CHITCHAT_PHRASES = frozenset({
    "hi", "hello", "hey", "yo", "sup", "thanks", "thank you", "thx", "ok", "okay",
    "cool", "great", "nice", "good morning", "good afternoon", "good evening",
    "good night", "bye", "goodbye", "see you", "got it", "understood",
})

_ARCH_QUERY_RE = re.compile(
    r"\b(?:architecture|modelgateway|model\s+gateway|permission\s+broker|tool\s+executor|"
    r"tool\s+registry|capability\s+registry|pc\s+(?:device\s+)?worker|cognitive\s+cycle|"
    r"nine[- ]stage|graphrag|tauri|sunday\s+core|cloud\s+api|orchestrator|pgvector|"
    r"alembic|device\s+protocol|how\s+does\s+sunday\s+work|subsystems?|tech\s+stack|"
    r"what\s+stack)\b",
    re.IGNORECASE,
)

_USER_PROFILE_QUERY_RE = re.compile(
    r"\b(?:what\s+(?:knowledge\s+)?(?:do\s+(?:you|u)|can\s+(?:you|u))\s+(?:know|have|remember)\s+about\s+me|"
    r"what(?:'s| is)\s+in\s+(?:your|my)\s+memory|"
    r"tell\s+me\s+what\s+(?:you|u)\s+(?:know|remember)\s+about\s+me|"
    r"who\s+am\s+i|tell\s+me\s+about\s+myself|"
    r"what\s+are\s+my\s+(?:preferences|goals|interests|workflows)|"
    r"what\s+do\s+(?:you|u)\s+remember\s+about\s+my)\b",
    re.IGNORECASE,
)

_ASSISTANT_IDENTITY_RE = re.compile(
    r"\b(?:who\s+(?:are|r)\s+(?:you|u)|who\s+is\s+sunday|what\s+is\s+sunday|"
    r"tell\s+me\s+about\s+yourself|introduce\s+yourself)\b",
    re.IGNORECASE,
)

DURABLE_SESSION_KINDS = frozenset({"interactive", "user", "manual"})
GATED_SESSION_KINDS = frozenset({"scheduled", "heartbeat", "subagent", "retry"})


def evaluate_session_memory_gate(
    session_kind: str = "interactive",
    *,
    explicit_promote: bool = False,
) -> Dict[str, Any]:
    """OpenClaw-inspired session-kind gating so cron/heartbeat/subagent/retry runs don't pollute durable memory."""
    kind = str(session_kind or "interactive").strip().lower() or "interactive"
    if explicit_promote or kind in DURABLE_SESSION_KINDS:
        return {"allow_durable_write": True, "target": "durable_memory", "session_kind": kind}
    if kind in GATED_SESSION_KINDS:
        return {"allow_durable_write": False, "target": "task_artifact", "session_kind": kind}
    return {"allow_durable_write": True, "target": "durable_memory", "session_kind": kind}


def build_owner_and_daily_context(
    profile: Optional[PersonalProfile],
    recent_items: List[Any],
    *,
    max_chars: int = 2400,
) -> str:
    """Leon-inspired compact OWNER + Daily Summary prompt tier with stale/expired filtering & recency sort."""
    lines: List[str] = ["## OWNER.md (Compact Profile)"]
    if profile is not None:
        if getattr(profile, "explicit_facts", None):
            lines.append(f"- Identity: {'; '.join(str(x) for x in profile.explicit_facts[:3])}")
        if getattr(profile, "active_projects", None):
            lines.append(f"- Projects: {', '.join(str(x) for x in profile.active_projects[:4])}")
        if getattr(profile, "preferred_workflows", None):
            lines.append(f"- Workflows: {', '.join(str(x) for x in profile.preferred_workflows[:4])}")
        if getattr(profile, "communication_preferences", None):
            lines.append(f"- Preferences: {', '.join(str(x) for x in profile.communication_preferences[:4])}")

    now_utc = datetime.now(timezone.utc)
    active_items: List[tuple[int, float, int, str, str]] = []
    for idx, item in enumerate(recent_items):
        is_dict = isinstance(item, dict)
        status = item.get("status") if is_dict else getattr(item, "status", None)
        status_val = str(getattr(status, "value", status) or "active").strip().lower()
        if status_val in {"expired", "superseded", "deleted", "archived"}:
            continue
        exp_raw = item.get("expires_at") if is_dict else getattr(item, "expires_at", None)
        if exp_raw:
            try:
                exp_dt = exp_raw if isinstance(exp_raw, datetime) else datetime.fromisoformat(str(exp_raw).replace("Z", "+00:00"))
                if exp_dt.tzinfo is None:
                    exp_dt = exp_dt.replace(tzinfo=timezone.utc)
                if exp_dt <= now_utc:
                    continue
            except Exception as exc:
                logger.debug("Ignored error in build_owner_and_daily_context: %s", exc)
        ts_raw = (item.get("updated_at") or item.get("created_at")) if is_dict else (getattr(item, "updated_at", None) or getattr(item, "created_at", None))
        has_ts = 0
        ts_epoch = 0.0
        if ts_raw:
            try:
                ts_dt = ts_raw if isinstance(ts_raw, datetime) else datetime.fromisoformat(str(ts_raw).replace("Z", "+00:00"))
                if ts_dt.tzinfo is None:
                    ts_dt = ts_dt.replace(tzinfo=timezone.utc)
                has_ts = 1
                ts_epoch = ts_dt.timestamp()
            except Exception as exc:
                logger.debug("Ignored error in build_owner_and_daily_context: %s", exc)
        content = item.get("content") if is_dict else getattr(item, "content", str(item))
        mtype_raw = item.get("memory_type") if is_dict else getattr(item, "memory_type", "episodic")
        mtype = str(getattr(mtype_raw, "value", mtype_raw) or "episodic").strip().lower()
        clean = " ".join(str(content or "").split())[:260]
        if clean:
            active_items.append((has_ts, ts_epoch, -idx, mtype, clean))

    if any(x[0] == 1 for x in active_items):
        active_items.sort(key=lambda x: (x[0], x[1], x[2]), reverse=True)

    # Prioritize newest durable semantic/procedural facts without dropping distinct attributes of the same project
    _subject_stop = {"is", "to", "in", "of", "on", "at", "by", "for", "an", "as", "or", "be", "we", "it", "the", "and", "was", "are"}
    raw_semantic = [x for x in active_items if x[3] in {"semantic", "procedural"}]
    semantic_rows: List[tuple[int, float, int, str, str]] = []
    superseded_semantic: set[str] = set()
    seen_subjects: List[set[str]] = []

    def _is_same_subject_update(a: set[str], b: set[str]) -> bool:
        if not a or not b:
            return False
        overlap = a & b
        union = a | b
        jaccard = len(overlap) / len(union) if union else 0.0
        return jaccard >= 0.55 or (len(overlap) >= 2 and (len(overlap) / max(1, min(len(a), len(b)))) >= 0.6)

    for row in raw_semantic:
        toks = {t for t in re.findall(r"[a-z0-9]{2,}", row[4].lower()) if t not in _subject_stop and not t.isdigit()}
        if any(_is_same_subject_update(toks, prev) for prev in seen_subjects):
            superseded_semantic.add(row[4])
            continue
        semantic_rows.append(row)
        seen_subjects.append(toks)
    episodic_rows = [x for x in active_items if x[3] not in {"semantic", "procedural"}]
    max_items = 10
    selected: List[tuple[int, float, int, str, str]] = semantic_rows[:7] + episodic_rows[: max(3, max_items - len(semantic_rows[:7]))]
    if len(selected) < max_items:
        seen_clean = {x[4] for x in selected} | superseded_semantic
        for x in semantic_rows + episodic_rows:
            if x[4] not in seen_clean:
                selected.append(x)
                seen_clean.add(x[4])
            if len(selected) >= max_items:
                break

    lines.append("## DAILY.md (Recent Summary)")
    for _, _, _, _, clean in selected[:max_items]:
        lines.append(f"- {clean}")
    joined = "\n".join(lines)
    if len(joined) > max_chars:
        return joined[: max(0, max_chars - 3)].rstrip() + "..."
    return joined


def export_markdown_memory(
    profile: Optional[PersonalProfile],
    items: List[Any],
) -> Dict[str, str]:
    """Export USER.md, MEMORY.md, and DAILY.md human-inspectable Markdown views over SQL memory."""
    user_lines = ["# USER.md"]
    if profile is not None:
        if getattr(profile, "explicit_facts", None):
            user_lines.append(f"- **Facts:** {'; '.join(str(x) for x in profile.explicit_facts)}")
        if getattr(profile, "active_projects", None):
            user_lines.append(f"- **Active Projects:** {', '.join(str(x) for x in profile.active_projects)}")
        if getattr(profile, "preferred_workflows", None):
            user_lines.append(f"- **Preferred Workflows:** {', '.join(str(x) for x in profile.preferred_workflows)}")
        if getattr(profile, "technical_expertise", None):
            user_lines.append(f"- **Expertise:** {', '.join(str(x) for x in profile.technical_expertise)}")

    mem_lines = ["# MEMORY.md"]
    daily_lines = ["# DAILY.md"]
    for item in items:
        content = getattr(item, "content", None) or (item.get("content") if isinstance(item, dict) else str(item))
        mtype = getattr(item, "memory_type", None) or (item.get("memory_type") if isinstance(item, dict) else "semantic")
        created = getattr(item, "created_at", None) or (item.get("created_at") if isinstance(item, dict) else "")
        line = f"- [{mtype}] {content}"
        if str(mtype).lower() == "episodic":
            daily_lines.append(f"- ({created}) {content}" if created else f"- {content}")
        else:
            mem_lines.append(line)

    user_md = "\n".join(user_lines)
    memory_md = "\n".join(mem_lines)
    daily_md = "\n".join(daily_lines)
    return {
        "USER.md": user_md,
        "MEMORY.md": memory_md,
        "DAILY.md": daily_md,
        "combined_markdown": "\n\n".join([user_md, memory_md, daily_md]),
    }


def classify_memory_query_intent(message: str) -> str:
    """Classify a conversational message into a retrieval intent bucket."""
    raw = (message or "").strip()
    if not raw:
        return "chitchat"
    normalized = re.sub(r"[!.,?]+$", "", raw.lower()).strip()
    if normalized in _CHITCHAT_PHRASES or (len(normalized.split()) <= 2 and normalized in _CHITCHAT_PHRASES):
        return "chitchat"
    if _USER_PROFILE_QUERY_RE.search(raw):
        return "user_profile"
    has_arch = bool(_ARCH_QUERY_RE.search(raw))
    if _ASSISTANT_IDENTITY_RE.search(raw):
        return "project_architecture" if has_arch else "assistant_identity"
    if has_arch:
        return "project_architecture"
    return "specific_recall"


def _is_low_level_architecture_item(content: str, project_tag: Optional[str] = None) -> bool:
    """Identify low-level Sunday architecture/triple items so user-profile queries stay focused on the user."""
    if is_architecture_noise(content):
        return True
    low = (content or "").strip().lower()
    if project_tag == "Sunday" and any(
        k in low for k in ("**", "protocol", "registry", "broker", "executor", "gateway", "pgvector", "alembic")
    ):
        return True
    return False


def _normalize_conversation_id(
    conversation_id: Optional[str],
    account_id: Union[UUID, str],
    owner_id: Optional[Union[UUID, str]] = None,
) -> str:
    """Normalize any conversation identifier into a valid UUID string for PGUILD/SQL storage."""
    raw = str(conversation_id or "").strip()
    if not raw:
        return str(uuid4())
    try:
        return str(UUID(raw))
    except ValueError:
        scope = f"{account_id}:{owner_id}" if (owner_id is not None and str(owner_id) != str(account_id)) else f"{account_id}"
        return str(uuid5(NAMESPACE_URL, f"sunday-conversation:{scope}:{raw}"))


class CognitiveMemoryBridge:
    """Cloud-authoritative memory bridge for DefaultCognitiveBrain, Orchestrator, and Chat."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        model_gateway: Optional[Any] = None,
    ) -> None:
        self.session_factory = session_factory
        self.model_gateway = model_gateway
        self.repo = SqlMemoryRepository(session_factory)
        self.retriever = HybridRetriever(model_gateway=model_gateway)
        self.profile_service = PersonalProfileService(session_factory)
        self.consolidator = MemoryConsolidator(session_factory, self.repo)
        self.kg_engine = KnowledgeGraphEngine(session_factory, self.repo, self.profile_service)
        self.emotion_engine = EmotionalIntelligenceEngine()
        self._pending_forget_confirmations: Dict[tuple[str, str], Dict[str, Any]] = {}
        self.metrics: Dict[str, Any] = {
            "last_retrieval_ms": 0.0,
            "last_extraction_ms": 0.0,
            "memories_extracted": 0,
            "extraction_failures": 0,
            "self_edits_applied": 0,
            "graph_hops_expanded": 0,
        }

    async def retrieve(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        query: str,
        task_privacy: Union[PrivacyLevel, str] = PrivacyLevel.INTERNAL,
        is_online_model: bool = False,
        limit: int = 8,
        task_id: Optional[Union[UUID, str]] = None,
        min_relevance: float = 0.0,
        expand_graph: bool = True,
    ) -> List[RecalledMemoryItem]:
        t0 = time.perf_counter()
        async with self.session_factory() as session:
            bundle = await self.retriever.retrieve(
                session,
                account_id=account_id,
                owner_id=owner_id,
                query=query,
                task_privacy=task_privacy,
                is_online_model=is_online_model,
                limit=limit,
                task_id=task_id,
                min_relevance=min_relevance,
            )
            await session.commit()
            items = list(bundle.items)

        # Cognee-style 1-hop graph neighbor expansion for associative recall
        if expand_graph and items and len(items) < limit:
            try:
                seed_ids = [str(it.id) for it in items[:4]]
                neighbors = await self.kg_engine.expand_neighbors(
                    account_id=account_id,
                    owner_id=owner_id,
                    seed_ids=seed_ids,
                    is_online_model=is_online_model,
                    task_privacy=task_privacy,
                    limit=max(1, min(4, limit - len(items))),
                )
                existing_ids = {str(it.id) for it in items}
                for nb_item, rel in neighbors:
                    if str(nb_item.id) in existing_ids:
                        continue
                    existing_ids.add(str(nb_item.id))
                    mtype = str(getattr(nb_item.memory_type, "value", nb_item.memory_type))
                    sens = str(getattr(nb_item.sensitivity, "value", nb_item.sensitivity)).lower()
                    items.append(
                        RecalledMemoryItem(
                            id=str(nb_item.id),
                            content=nb_item.content,
                            memory_type=mtype,
                            sensitivity=sens,
                            importance=float(nb_item.importance or 0.5),
                            confidence=float(nb_item.confidence or 0.8),
                            score=round(min(0.95, float(rel.confidence or 0.75) * 0.85), 4),
                            provenance=MemoryProvenance(
                                source_type=str(nb_item.source_type or "graph_hop"),
                                source_id=nb_item.source_id,
                                created_at=nb_item.created_at,
                                confidence=float(nb_item.confidence or 0.8),
                                account_id=nb_item.account_id,
                                owner_id=nb_item.owner_id,
                            ),
                            created_at=nb_item.created_at,
                            updated_at=nb_item.updated_at,
                            version=int(nb_item.version or 1),
                        )
                    )
                    self.metrics["graph_hops_expanded"] += 1
            except Exception as exc:
                logger.debug("Graph neighbor expansion skipped: %s", exc)

        self.metrics["last_retrieval_ms"] = round((time.perf_counter() - t0) * 1000.0, 2)
        return items[:limit]

    async def prepare_conversation_context(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        message: str,
        history: Optional[List[Dict[str, Any]]] = None,
        is_online_model: bool = False,
        voice_mode: bool = False,
        conversation_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Assemble bounded personal intelligence context before streaming a response."""
        t0 = time.perf_counter()
        acc, own = str(account_id), str(owner_id)
        await self._apply_explicit_turn_memory_directives(
            account_id=acc,
            owner_id=own,
            message=message,
            history=history,
            conversation_id=conversation_id,
        )
        raw_profile, prior_emotion = await self.profile_service.get_profile(acc, own)
        profile, _ = sanitize_profile(raw_profile)
        memory_intent = classify_memory_query_intent(message)

        # Emotional assessment (respects user toggle & decays old emotions)
        assessment = self.emotion_engine.analyze(
            message,
            history=history,
            prior_state=prior_emotion,
            voice_mode=voice_mode,
            enabled=profile.settings.emotional_inference_enabled,
        )

        disabled = {c.lower() for c in profile.settings.disabled_categories}
        recalled: List[RecalledMemoryItem] = []

        async def _load_recalled() -> List[RecalledMemoryItem]:
            if memory_intent == "chitchat":
                return []
            if memory_intent == "assistant_identity":
                try:
                    raw_recalled = await self.retrieve(
                        account_id=acc,
                        owner_id=own,
                        query="System Overview Sunday personal AI assistant",
                        is_online_model=is_online_model,
                        limit=4,
                        min_relevance=0.30,
                        expand_graph=False,
                    )
                    return [
                        r for r in raw_recalled
                        if str(r.memory_type).lower() not in disabled
                        and "**" not in r.content
                        and not is_architecture_noise(r.content)
                    ][:2]
                except Exception as exc:
                    logger.warning("Assistant identity memory retrieval degraded: %s", exc)
                    return []
            if memory_intent == "project_architecture":
                try:
                    raw_recalled = await self.retrieve(
                        account_id=acc,
                        owner_id=own,
                        query=message or "Sunday architecture",
                        is_online_model=is_online_model,
                        limit=6,
                        min_relevance=0.20,
                        expand_graph=True,
                    )
                    return [r for r in raw_recalled if str(r.memory_type).lower() not in disabled][:6]
                except Exception as exc:
                    logger.warning("Architecture memory retrieval degraded: %s", exc)
                    return []
            if memory_intent == "user_profile":
                try:
                    allowed_sens = (
                        get_allowed_sensitivities(task_privacy=PrivacyLevel.INTERNAL, is_online_model=True)
                        if is_online_model
                        else {"public", "internal", "sensitive", "private"}
                    )
                    raw_recalled, recent_items = await asyncio.gather(
                        self.retrieve(
                            account_id=acc,
                            owner_id=own,
                            query=message or "user profile facts preferences",
                            is_online_model=is_online_model,
                            limit=12,
                            min_relevance=0.0,
                            expand_graph=False,
                        ),
                        self.repo.list_by_scope(
                            acc,
                            own,
                            sensitivities=sorted(allowed_sens),
                            limit=48,
                            order_by="importance_desc",
                        ),
                    )
                    filtered_recalled = [
                        r for r in raw_recalled
                        if str(r.memory_type).lower() not in disabled
                        and not _is_low_level_architecture_item(r.content)
                    ]
                    personal_first: List[RecalledMemoryItem] = list(filtered_recalled)
                    seen_ids = {str(r.id) for r in personal_first}
                    secondary_items: List[RecalledMemoryItem] = []

                    for item in recent_items:
                        item_id = str(item.id)
                        mtype = str(getattr(item.memory_type, "value", item.memory_type))
                        sens = str(getattr(item.sensitivity, "value", item.sensitivity)).lower()
                        if item_id in seen_ids or mtype.lower() in disabled or sens not in allowed_sens:
                            continue
                        rec = RecalledMemoryItem(
                            id=item_id,
                            content=item.content,
                            memory_type=mtype,
                            sensitivity=sens,
                            importance=float(item.importance or 0.5),
                            confidence=float(item.confidence or 0.8),
                            score=float(item.importance or 0.5),
                            provenance=MemoryProvenance(
                                source_type=str(item.source_type or "user_statement"),
                                source_id=item.source_id,
                                created_at=item.created_at,
                                confidence=float(item.confidence or 0.8),
                                account_id=item.account_id,
                                owner_id=item.owner_id,
                            ),
                            created_at=item.created_at,
                            updated_at=item.updated_at,
                            version=int(item.version or 1),
                        )
                        seen_ids.add(item_id)
                        if _is_low_level_architecture_item(item.content, getattr(item, "project_tag", None)):
                            if "**" not in item.content:
                                secondary_items.append(rec)
                        else:
                            personal_first.append(rec)

                    return personal_first[:8] if personal_first else secondary_items[:3]
                except Exception as exc:
                    logger.warning("User profile memory recall degraded: %s", exc)
                    return []
            # specific_recall: keep broad recall headroom for multi-fact queries and long workspace prompts
            try:
                clean_query = re.sub(
                    r"(?im)^\s*(?:working\s+directory|workspace(?:\s+directory)?)\s*:[^\r\n]*\r?\n?",
                    "",
                    message or "",
                ).strip() or (message or "active goals and user preferences")
                raw_recalled = await self.retrieve(
                    account_id=acc,
                    owner_id=own,
                    query=clean_query,
                    is_online_model=is_online_model,
                    limit=12,
                    min_relevance=0.18,
                    expand_graph=False,
                )
                results = [r for r in raw_recalled if str(r.memory_type).lower() not in disabled][:12]
                if re.search(
                    r"(?<![a-z])(previous(?:ly|_value)?|prior|earlier|formerly|old|original|before|used\s+to|history|changed|updated(?:\s+from)?)(?![a-z])",
                    clean_query,
                    re.IGNORECASE,
                ):
                    try:
                        allowed_sens = get_allowed_sensitivities(
                            task_privacy=PrivacyLevel.INTERNAL,
                            is_online_model=is_online_model,
                        )
                        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)
                        q_toks = {t for t in re.findall(r"[a-z0-9]{3,}", clean_query.lower())}
                        async with self.session_factory() as session:
                            sup_stmt = (
                                select(MemoryItem)
                                .where(
                                    MemoryItem.account_id == acc,
                                    MemoryItem.owner_id == own,
                                    MemoryItem.status.in_((MemoryStatus.ARCHIVED.value, "superseded")),
                                    MemoryItem.sensitivity.in_(allowed_sens),
                                    or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now_naive),
                                )
                                .order_by(MemoryItem.updated_at.desc())
                                .limit(12)
                            )
                            sup_rows = list((await session.execute(sup_stmt)).scalars().all())
                        existing_sup_ids = {str(r.id) for r in results}
                        sup_added = 0
                        for sup in sup_rows:
                            sup_id = str(sup.id)
                            sup_mtype = str(getattr(sup.memory_type, "value", sup.memory_type)).lower()
                            if sup_id in existing_sup_ids or sup_mtype in disabled:
                                continue
                            sup_toks = {t for t in re.findall(r"[a-z0-9]{3,}", (sup.content or "").lower())}
                            if q_toks and sup_toks and not (q_toks & sup_toks):
                                continue
                            sup_sens = str(getattr(sup.sensitivity, "value", sup.sensitivity)).lower()
                            results.append(
                                RecalledMemoryItem(
                                    id=sup_id,
                                    content=f"[Previously (superseded)]: {sup.content}",
                                    memory_type=sup_mtype,
                                    sensitivity=sup_sens,
                                    importance=float(sup.importance or 0.5),
                                    confidence=float(sup.confidence or 0.8),
                                    score=0.72,
                                    provenance=MemoryProvenance(
                                        source_type="superseded_history",
                                        source_id=sup.source_id,
                                        created_at=sup.created_at,
                                        confidence=float(sup.confidence or 0.8),
                                        account_id=sup.account_id,
                                        owner_id=sup.owner_id,
                                    ),
                                    created_at=sup.created_at,
                                    updated_at=sup.updated_at,
                                    version=int(sup.version or 1),
                                )
                            )
                            existing_sup_ids.add(sup_id)
                            sup_added += 1
                            if sup_added >= 4:
                                break
                    except Exception as sup_exc:
                        logger.warning("Superseded history recall degraded: %s", sup_exc)
                return results
            except Exception as exc:
                logger.warning("Conversational memory retrieval degraded: %s", exc)
                return []

        async def _load_project_info() -> Dict[str, Any]:
            if memory_intent in {"chitchat", "assistant_identity"}:
                return {"project_summaries": {}, "unfinished_goals": []}
            try:
                return await self.consolidator.get_project_summaries_and_unfinished_goals(
                    account_id=acc,
                    owner_id=own,
                    is_online_model=is_online_model,
                )
            except Exception as exc:
                logger.warning("Project consolidation summary degraded: %s", exc)
                return {"project_summaries": {}, "unfinished_goals": []}

        async def _load_persisted_history() -> List[Dict[str, str]]:
            if history or not conversation_id:
                return []
            try:
                norm_conv_id = _normalize_conversation_id(conversation_id, acc, owner_id=own)
                async with self.session_factory() as session:
                    conv_stmt = select(Conversation).where(
                        Conversation.id == norm_conv_id,
                        Conversation.account_id == acc,
                        Conversation.owner_id == own,
                    )
                    conv = (await session.execute(conv_stmt)).scalar_one_or_none()
                    if conv is None:
                        return []
                    msg_stmt = (
                        select(Message)
                        .where(Message.conversation_id == conv.id)
                        .order_by(Message.created_at.desc())
                        .limit(200)
                    )
                    rows = list((await session.execute(msg_stmt)).scalars().all())
                    return [{"role": m.role, "content": m.content} for m in reversed(rows)]
            except Exception as exc:
                logger.warning("Persisted history lookup degraded: %s", exc)
                return []

        async def _load_saved_preferences() -> List[str]:
            try:
                pref_items = await self.repo.list_by_scope(
                    acc, own, memory_type=MemoryType.PREFERENCE.value, limit=30
                )
                return [str(it.content or "").strip() for it in pref_items if str(it.content or "").strip()]
            except Exception as exc:
                logger.debug("Saved preferences lookup degraded: %s", exc)
                return []

        recalled, project_info, persisted_history, saved_preferences = await asyncio.gather(
            _load_recalled(),
            _load_project_info(),
            _load_persisted_history(),
            _load_saved_preferences(),
        )

        latency_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self.metrics["last_retrieval_ms"] = latency_ms

        return {
            "memory_active": True,
            "memory_intent": memory_intent,
            "stored_memory_count": len(recalled),
            "profile": profile,
            "profile_summary": PersonalProfileService.format_for_prompt(
                profile, intent=memory_intent, already_sanitized=True
            ),
            "core_blocks_text": PersonalProfileService.format_core_blocks_for_prompt(
                profile, intent=memory_intent, already_sanitized=True
            ),
            "core_memory_blocks": dict(profile.core_memory_blocks),
            "recalled_memories": recalled,
            "saved_preferences": saved_preferences,
            "owner_daily_summary": build_owner_and_daily_context(profile, recalled),
            "project_summaries": project_info.get("project_summaries", {}),
            "unfinished_goals": project_info.get("unfinished_goals", []) if profile.settings.proactive_enabled else [],
            "emotional_assessment": assessment,
            "emotional_guidance": EmotionalIntelligenceEngine.format_prompt_guidance(assessment),
            "persisted_history": persisted_history,
            "retrieval_latency_ms": latency_ms,
        }

    async def persist_turn_messages(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        conversation_id: Optional[str],
        user_message: str,
        assistant_message: str,
    ) -> tuple[str, str, str]:
        """Persist user & assistant messages with stable UUIDs scoped to (account_id, owner_id)."""
        acc, own = str(account_id), str(owner_id)
        conv_id = _normalize_conversation_id(conversation_id, acc, owner_id=own)
        user_msg_id = str(uuid4())
        assistant_msg_id = str(uuid4())

        async with self.session_factory() as session:
            stmt = select(Conversation).where(Conversation.id == conv_id)
            conv = (await session.execute(stmt)).scalar_one_or_none()
            if conv is not None and (conv.account_id != acc or conv.owner_id != own):
                # Never append into another tenant/owner's conversation on colliding conversation_id
                conv_id = str(uuid4())
                conv = None
            if conv is None:
                conv = Conversation(
                    id=conv_id,
                    account_id=acc,
                    owner_id=own,
                    title=(user_message.strip()[:80] or "Conversation"),
                )
                session.add(conv)
            if user_message.strip():
                session.add(
                    Message(
                        id=user_msg_id,
                        conversation_id=conv_id,
                        role="user",
                        content=user_message.strip()[:16000],
                    )
                )
            if assistant_message.strip():
                session.add(
                    Message(
                        id=assistant_msg_id,
                        conversation_id=conv_id,
                        role="assistant",
                        content=assistant_message.strip()[:16000],
                    )
                )
            await session.commit()
        return conv_id, user_msg_id, assistant_msg_id

    def _resolve_embedding_model_name(self) -> str:
        embed_model = "nomic-embed-text"
        if hasattr(self.model_gateway, "catalog"):
            emb_models = [
                m for m in self.model_gateway.catalog.list()
                if getattr(m, "enabled", True) and any(getattr(c, "value", c) == "embedding" for c in getattr(m, "capabilities", []))
            ]
            if emb_models:
                embed_model = emb_models[0].name
        return embed_model

    async def _best_effort_embed_memories_batch(
        self,
        *,
        account_id: str,
        owner_id: str,
        items: List[tuple[str, str]],
    ) -> None:
        """Compute and persist vector embeddings for a batch of memories in a single ModelGateway.embed() call."""
        valid = [(mid, txt) for mid, txt in items if txt and txt.strip()]
        if not valid or self.model_gateway is None or not hasattr(self.model_gateway, "embed"):
            return
        try:
            vectors = await self.model_gateway.embed([txt for _, txt in valid])
            if not vectors:
                return
            embed_model = self._resolve_embedding_model_name()
            for (memory_id, _), vec in zip(valid, vectors):
                if not vec:
                    continue
                await self.repo.add_embedding(
                    account_id=account_id,
                    owner_id=owner_id,
                    memory_id=memory_id,
                    embedding=vec,
                    embedding_model=embed_model,
                )
        except Exception as exc:
            logger.debug("Best-effort batch memory embedding skipped: %s", exc)

    async def _best_effort_embed_memory(
        self,
        *,
        account_id: str,
        owner_id: str,
        memory_id: str,
        content: str,
    ) -> None:
        """Compute and persist vector embeddings for a single memory item without blocking on embedder unavailability."""
        await self._best_effort_embed_memories_batch(
            account_id=account_id,
            owner_id=owner_id,
            items=[(memory_id, content)],
        )

    async def process_conversation_turn_async(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        conversation_id: Optional[str],
        user_message: str,
        assistant_message: str,
        emotional_assessment: Optional[EmotionalAssessment] = None,
        session_kind: str = "interactive",
        explicit_promote: bool = False,
    ) -> Dict[str, Any]:
        """Background pipeline: persist messages, extract & consolidate memories, update profile."""
        t0 = time.perf_counter()
        acc, own = str(account_id), str(owner_id)
        gate = evaluate_session_memory_gate(session_kind, explicit_promote=explicit_promote)
        if not gate["allow_durable_write"]:
            return {
                "gated": True,
                "target": gate["target"],
                "session_kind": gate["session_kind"],
                "stored_ids": [],
                "elapsed_ms": round((time.perf_counter() - t0) * 1000.0, 2),
            }
        try:
            conv_id, user_msg_id, _ = await self.persist_turn_messages(
                account_id=acc,
                owner_id=own,
                conversation_id=conversation_id,
                user_message=user_message,
                assistant_message=assistant_message,
            )

            profile, _ = await self.profile_service.get_profile(acc, own)

            # Update bounded emotional snapshot if signals were meaningful
            emotional_snapshot: Optional[Dict[str, Any]] = None
            if (
                emotional_assessment is not None
                and emotional_assessment.enabled
                and not emotional_assessment.is_ambiguous
            ):
                emotional_snapshot = {
                    "signals": emotional_assessment.signals,
                    "dominant_signal": emotional_assessment.dominant_signal,
                    "confidence": emotional_assessment.confidence,
                    "assessed_at": emotional_assessment.assessed_at.isoformat(),
                }

            extraction = await extract_conversational_memories(
                user_message,
                assistant_message,
                gateway=self.model_gateway,
                prefer_local=True,
            )

            stored_ids: List[str] = []
            to_embed: List[tuple[str, str]] = []
            profile_dirty = False
            disabled = {c.lower() for c in profile.settings.disabled_categories}
            is_arch_doc = any(is_architecture_noise(c.content) or "**" in c.content for c in extraction.candidates)
            for cand in extraction.candidates:
                if cand.memory_type.lower() in disabled:
                    continue
                item = await self.consolidator.ingest_candidate(
                    account_id=acc,
                    owner_id=own,
                    candidate=cand,
                    conversation_id=conv_id,
                    message_id=user_msg_id,
                    retention_days=profile.settings.retention_days,
                )
                if item is not None:
                    stored_ids.append(str(item.id))
                    to_embed.append((str(item.id), item.content))
                if cand.profile_bucket:
                    val_clean = cand.content.split(":", 1)[-1].strip() if ":" in cand.content and len(cand.content.split(":", 1)[0]) <= 30 else cand.content.strip()
                    skip_arch_profile = is_architecture_noise(val_clean) or "**" in val_clean or (
                        is_arch_doc and cand.project_tag == "Sunday" and cand.profile_bucket in {"active_projects", "technical_expertise", "preferred_workflows"}
                    )
                    if not skip_arch_profile:
                        if PersonalProfileService.apply_observation_in_memory(
                            profile,
                            bucket=cand.profile_bucket,
                            value=val_clean,
                            ttl_hours=12.0 if cand.is_temporary else None,
                        ):
                            profile_dirty = True
                    should_mirror_core = (
                        not cand.is_temporary
                        and not skip_arch_profile
                        and len(val_clean) <= 220
                    )
                    if should_mirror_core:
                        core_block_target: Optional[str] = None
                        if cand.profile_bucket in {"explicit_facts", "explicit_interests", "technical_expertise"}:
                            core_block_target = "human"
                        elif cand.profile_bucket in {"active_projects", "long_term_goals"}:
                            core_block_target = "active_goals"
                        elif cand.profile_bucket in {"preferred_workflows", "communication_preferences"}:
                            core_block_target = "persona"
                        if core_block_target:
                            _, block_changed = PersonalProfileService.apply_core_block_in_memory(
                                profile,
                                block=core_block_target,
                                action="append",
                                content=val_clean,
                            )
                            if block_changed:
                                profile_dirty = True

            if to_embed:
                await self._best_effort_embed_memories_batch(
                    account_id=acc,
                    owner_id=own,
                    items=to_embed,
                )
            if profile_dirty or emotional_snapshot is not None:
                await self.profile_service.save_profile(
                    acc, own, profile, emotional_state=emotional_snapshot
                )

            elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
            self.metrics["last_extraction_ms"] = elapsed_ms
            self.metrics["memories_extracted"] += len(stored_ids)
            return {"conversation_id": conv_id, "stored_ids": stored_ids, "elapsed_ms": elapsed_ms}
        except Exception as exc:
            self.metrics["extraction_failures"] += 1
            logger.warning("Async conversational memory extraction failed safely: %s", exc)
            return {"error": str(exc), "stored_ids": []}

    async def list_memories(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        query: Optional[str] = None,
        memory_type: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        acc, own = str(account_id), str(owner_id)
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
                .limit(min(200, max(1, limit)))
            )
            if memory_type:
                stmt = stmt.where(MemoryItem.memory_type == memory_type)
            rows = list((await session.execute(stmt)).scalars().all())

        q = (query or "").strip().lower()
        results: List[Dict[str, Any]] = []
        for r in rows:
            if q and q not in r.content.lower() and q not in (r.project_tag or "").lower():
                continue
            try:
                meta = json.loads(r.metadata_json or "{}")
            except Exception:
                meta = {}
            results.append(
                {
                    "id": str(r.id),
                    "memory_type": r.memory_type,
                    "content": r.content,
                    "confidence": r.confidence,
                    "importance": r.importance,
                    "sensitivity": r.sensitivity,
                    "source_type": r.source_type,
                    "source_id": r.source_id,
                    "project_tag": r.project_tag,
                    "metadata": meta,
                    "version": r.version,
                    "created_at": r.created_at.isoformat() if r.created_at else None,
                    "updated_at": r.updated_at.isoformat() if r.updated_at else None,
                    "expires_at": r.expires_at.isoformat() if r.expires_at else None,
                }
            )
        return results

    async def update_memory_content(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
        content: str,
        memory_type: Optional[str] = None,
        expected_version: Optional[int] = None,
    ) -> Dict[str, Any]:
        acc, own = str(account_id), str(owner_id)
        clean_content = sanitize_memory_text(content).strip()
        if not clean_content:
            raise ValueError("Memory content cannot be empty")
        item = await self.repo.get_by_id(account_id=acc, owner_id=own, memory_id=memory_id)
        if item is None:
            raise KeyError("Memory not found")
        old_content_txt = str(item.content or "")
        update_kwargs: Dict[str, Any] = {
            "expected_version": expected_version if expected_version is not None else item.version,
            "content": clean_content,
            "confidence": 1.0,
        }
        if memory_type is not None:
            update_kwargs["memory_type"] = memory_type
        updated = await self.repo.update(
            account_id=acc,
            owner_id=own,
            memory_id=memory_id,
            **update_kwargs,
        )
        await self._sync_profile_list_item(
            account_id=acc,
            owner_id=own,
            old_text=old_content_txt,
            new_text=clean_content,
        )
        await self._best_effort_embed_memory(
            account_id=acc,
            owner_id=own,
            memory_id=str(updated.id),
            content=updated.content,
        )
        return {"id": str(updated.id), "content": updated.content, "memory_type": updated.memory_type, "version": updated.version}

    async def delete_memory_item(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        memory_id: Union[UUID, str],
    ) -> bool:
        acc, own = str(account_id), str(owner_id)
        item = await self.repo.get_by_id(account_id=acc, owner_id=own, memory_id=memory_id)
        if item is None:
            return False
        old_content_txt = str(item.content or "")
        await self.repo.delete(account_id=acc, owner_id=own, memory_id=memory_id)
        await self._sync_profile_list_item(
            account_id=acc,
            owner_id=own,
            old_text=old_content_txt,
            new_text=None,
        )
        return True

    async def _sync_profile_list_item(
        self,
        *,
        account_id: str,
        owner_id: str,
        old_text: str,
        new_text: Optional[str],
    ) -> None:
        """Keep PersonalProfile lists/blocks in sync when a memory/preference item is edited or deleted."""
        old_clean = (old_text or "").strip()
        if not old_clean:
            return
        try:
            profile, _ = await self.profile_service.get_profile(account_id, owner_id)
            dirty = False
            for attr in ("preferred_workflows", "communication_preferences", "explicit_facts", "active_projects"):
                vals = getattr(profile, attr, None)
                if not isinstance(vals, list) or not vals:
                    continue
                new_vals: List[str] = []
                for v in vals:
                    if str(v).strip() == old_clean:
                        dirty = True
                        if new_text:
                            new_vals.append(new_text)
                    else:
                        new_vals.append(v)
                if dirty:
                    setattr(profile, attr, new_vals)
            for bname, btext in list((getattr(profile, "core_memory_blocks", None) or {}).items()):
                if not btext:
                    continue
                lines = btext.splitlines()
                out_lines: List[str] = []
                block_changed = False
                for ln in lines:
                    if ln.strip() == old_clean:
                        block_changed = True
                        if new_text:
                            out_lines.append(new_text)
                    else:
                        out_lines.append(ln)
                if block_changed:
                    profile.core_memory_blocks[bname] = "\n".join(out_lines).strip()
                    dirty = True
            if dirty:
                await self.profile_service.save_profile(account_id, owner_id, profile)
        except Exception as exc:
            logger.debug("Profile sync on memory edit/delete skipped: %s", exc)

    async def list_preferences(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        query: Optional[str] = None,
        limit: int = 50,
    ) -> List[Dict[str, Any]]:
        """List saved user preference memories (including corrections)."""
        return await self.list_memories(
            account_id=account_id,
            owner_id=owner_id,
            query=query,
            memory_type=MemoryType.PREFERENCE.value,
            limit=limit,
        )

    async def extract_and_save_correction_preference(
        self,
        *,
        account_id: str,
        owner_id: str,
        message: str,
        history: Optional[List[Dict[str, Any]]] = None,
    ) -> Optional[Dict[str, Any]]:
        """Persist explicit behavioral corrections as visible, editable PREFERENCE memories."""
        from sunday.memory.extraction import extract_behavioral_correction_text

        pref_text = extract_behavioral_correction_text(message, history=history)
        if not pref_text:
            return None
        acc, own = str(account_id), str(owner_id)
        existing = await self.repo.list_by_scope(acc, own, memory_type=MemoryType.PREFERENCE.value, limit=100)
        pref_low = pref_text.lower()
        for it in existing:
            if str(it.content or "").strip().lower() == pref_low:
                return {"id": str(it.id), "content": it.content, "memory_type": it.memory_type, "version": it.version}
        item = await self.repo.store(
            account_id=acc,
            owner_id=own,
            memory_type=MemoryType.PREFERENCE,
            content=pref_text,
            confidence=0.92,
            importance=0.88,
            sensitivity="internal",
            source_type="user_correction",
        )
        await self._best_effort_embed_memory(account_id=acc, owner_id=own, memory_id=str(item.id), content=pref_text)
        try:
            profile, _ = await self.profile_service.get_profile(acc, own)
            if pref_text not in profile.preferred_workflows:
                profile.preferred_workflows.append(pref_text)
                await self.profile_service.save_profile(acc, own, profile)
        except Exception as exc:
            logger.debug("Profile preferred_workflows sync skipped: %s", exc)
        return {"id": str(item.id), "content": item.content, "memory_type": item.memory_type, "version": item.version}

    async def record_task_outcome(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        task_id: Union[UUID, str],
        user_request: str,
        summary: str,
        success: bool,
    ) -> Optional[str]:
        def _strip_sensitive_lines(text: str) -> str:
            text_no_pem = re.sub(
                r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
                "",
                text or "",
                flags=re.MULTILINE,
            )
            kept: List[str] = []
            for line in text_no_pem.splitlines():
                low = line.lower()
                if detect_sensitive_content(line) or any(
                    tok in low for tok in ("ssn-", "do not share", "unrelated private", "medical reimbursement")
                ):
                    continue
                kept.append(line)
            return "\n".join(kept).strip()

        safe_req = _strip_sensitive_lines(user_request)[:1200]
        safe_sum = _strip_sensitive_lines(summary)[:600]
        if not safe_req and not safe_sum:
            logger.info("Skipping episodic memory write for task %s due to credential/private filter", task_id)
            return None
        raw = f"Task ({'completed' if success else 'failed'}): {safe_req} | Outcome: {safe_sum}"
        if detect_sensitive_content(raw):
            logger.info("Skipping episodic memory write for task %s due to credential pattern", task_id)
            return None
        clean = sanitize_memory_text(raw)
        if not clean.strip():
            return None
        item = await self.repo.store(
            account_id=account_id,
            owner_id=owner_id,
            memory_type=MemoryType.EPISODIC,
            content=clean,
            confidence=0.9 if success else 0.7,
            importance=0.6 if success else 0.75,
            sensitivity="internal",
            source_type="task_result",
            source_id=str(task_id),
        )
        await self._best_effort_embed_memory(
            account_id=str(account_id),
            owner_id=str(owner_id),
            memory_id=str(item.id),
            content=item.content,
        )
        try:
            await self.kg_engine.cognify_item(account_id=account_id, owner_id=owner_id, item=item)
        except Exception as exc:
            logger.debug("Ignored error in record_task_outcome: %s", exc)
        return str(item.id)

    async def get_memory_graph(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        query: Optional[str] = None,
        category: Optional[str] = None,
        user_name: str = "User",
    ) -> Dict[str, Any]:
        """Return radial cobweb Knowledge Graph, Hermes working memory blocks, and stats."""
        return await self.kg_engine.build_memory_graph(
            account_id=account_id,
            owner_id=owner_id,
            query=query,
            category_filter=category,
            user_name=user_name,
        )

    async def execute_self_edit(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        action: str,
        block: Optional[str] = None,
        content: str = "",
        old_content: Optional[str] = None,
        memory_type: str = "semantic",
        project_tag: Optional[str] = None,
        relation_target: Optional[str] = None,
        relation_type: str = "relates_to",
    ) -> Dict[str, Any]:
        """Execute a Hermes/MemGPT working-memory self-edit or Cognee archival insertion."""
        acc, own = str(account_id), str(owner_id)
        act = (action or "core_append").strip().lower()
        clean_text = sanitize_memory_text(content or "").strip()

        if act in {"forget", "delete", "remove", "archival_delete", "core_delete"}:
            target_q = (old_content or clean_text or "").strip()
            if not target_q:
                raise ValueError("Memory target cannot be empty for forget/delete")
            res_forget = await self.forget_memories_matching(
                account_id=acc,
                owner_id=own,
                query=target_q,
            )
            self.metrics["self_edits_applied"] = int(self.metrics.get("self_edits_applied", 0)) + 1
            return {"action": "forget", **res_forget}

        if act in {"core_append", "core_replace", "core_overwrite", "append", "replace", "overwrite"}:
            if act in {"append", "replace", "overwrite"}:
                mode_act = act
            else:
                mode_act = act.replace("core_", "", 1)
            block_name = (block or "human").strip().lower()
            _, updated_text, replaced = await self.profile_service.update_core_block(
                acc,
                own,
                block=block_name,
                action=mode_act,
                content=clean_text,
                old_content=old_content,
            )
            if mode_act in {"replace", "overwrite"} and old_content:
                await self.forget_memories_matching(account_id=acc, owner_id=own, query=old_content, update_profile=False)
            mirrored_id: Optional[str] = None
            if mode_act in {"append", "replace"} and clean_text and block_name in {"human", "active_goals"} and not detect_sensitive_content(content):
                mapped_type = MemoryType.WORKING if block_name == "active_goals" else MemoryType.SEMANTIC
                item = await self.repo.store(
                    account_id=acc,
                    owner_id=own,
                    memory_type=mapped_type,
                    content=clean_text,
                    confidence=0.92,
                    importance=0.85,
                    sensitivity="internal",
                    source_type="hermes_self_edit",
                )
                mirrored_id = str(item.id)
                await self._best_effort_embed_memory(account_id=acc, owner_id=own, memory_id=mirrored_id, content=clean_text)
                try:
                    await self.kg_engine.cognify_item(account_id=acc, owner_id=own, item=item)
                except Exception as exc:
                    logger.debug("Ignored error in execute_self_edit: %s", exc)
            self.metrics["self_edits_applied"] = int(self.metrics.get("self_edits_applied", 0)) + 1
            return {
                "action": f"core_{mode_act}",
                "block": block_name,
                "updated_text": updated_text,
                "replaced": replaced,
                "memory_id": mirrored_id,
            }

        # Default: archival_insert
        if not clean_text:
            raise ValueError("Memory content cannot be empty")
        if detect_sensitive_content(content):
            raise ValueError("Refused to store unredacted secret pattern in archival memory")

        mtype = (memory_type or "semantic").strip().lower()
        if mtype not in {"episodic", "semantic", "preference", "procedural", "working"}:
            mtype = "semantic"

        item = await self.repo.store(
            account_id=acc,
            owner_id=own,
            memory_type=mtype,
            content=clean_text,
            confidence=0.92,
            importance=0.82,
            sensitivity="internal",
            source_type="hermes_archival_insert",
        )
        if project_tag:
            item.project_tag = project_tag
            await self.consolidator._set_extra_fields(item.id, project_tag, {})
        await self._best_effort_embed_memory(account_id=acc, owner_id=own, memory_id=str(item.id), content=clean_text)

        peers: Optional[List[MemoryItem]] = None
        if relation_target:
            peers = await self.repo.list_by_scope(acc, own, limit=60)
            rel_t_low = relation_target.strip().lower()
            for p in peers:
                if p.id == item.id:
                    continue
                if rel_t_low == str(p.id).lower() or rel_t_low in p.content.lower() or (p.project_tag and rel_t_low == p.project_tag.lower()):
                    await self.kg_engine._ensure_relation(item.id, relation_type or "relates_to", p.id, confidence=0.9)
                    break

        cognify_res = await self.kg_engine.cognify_item(
            account_id=acc,
            owner_id=own,
            item=item,
            peer_items=peers,
        )
        self.metrics["self_edits_applied"] = int(self.metrics.get("self_edits_applied", 0)) + 1
        return {
            "action": "archival_insert",
            "memory_id": str(item.id),
            "content": clean_text,
            "entities": cognify_res.get("entities", []),
            "triples": cognify_res.get("triples", []),
            "hub_key": cognify_res.get("hub_key", "Personal"),
        }

    async def ingest_parsed_document(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        parsed: Any,
        project_tag: Optional[str] = None,
        max_items: int = 12,
    ) -> List[Dict[str, Any]]:
        """Persist parsed Markdown document chunks into scoped memory and knowledge graph with provenance."""
        from pathlib import Path

        acc, own = str(account_id), str(owner_id)
        if isinstance(parsed, dict):
            path_val = str(parsed.get("path") or "")
            source_url = parsed.get("source_url")
            source_sha256 = str(parsed.get("source_sha256") or "")
            fmt_val = str(parsed.get("format") or "document")
            engine_val = str(parsed.get("converter_engine") or "native")
            chunks_raw = list(parsed.get("chunks") or [])
            md_content = str(parsed.get("markdown_content") or "")
        else:
            path_val = str(getattr(parsed, "path", "") or "")
            source_url = getattr(parsed, "source_url", None)
            source_sha256 = str(getattr(parsed, "source_sha256", "") or "")
            fmt_raw = getattr(parsed, "format", "document")
            fmt_val = str(getattr(fmt_raw, "value", fmt_raw))
            engine_val = str(getattr(parsed, "converter_engine", "native") or "native")
            chunks_raw = list(getattr(parsed, "chunks", None) or [])
            md_content = str(getattr(parsed, "markdown_content", "") or "")

        source_label = source_url or (Path(path_val).name if path_val else "document")
        sha_prefix = source_sha256[:12]

        entries: List[tuple[str, str, Dict[str, Any]]] = []
        for ch in chunks_raw:
            if isinstance(ch, dict):
                loc = str(ch.get("locator") or "section:1")
                txt = str(ch.get("text") or "").strip()
                cmeta = dict(ch.get("metadata") or {})
            else:
                loc = str(getattr(ch, "locator", "section:1") or "section:1")
                txt = str(getattr(ch, "text", "") or "").strip()
                cmeta = dict(getattr(ch, "metadata", None) or {})
            if txt:
                entries.append((loc, txt, cmeta))

        if not entries and md_content.strip():
            blocks = [b.strip() for b in re.split(r"\n\s*\n", md_content) if b.strip()]
            for idx, blk in enumerate(blocks[:max_items], start=1):
                entries.append((f"section:{idx}", blk, {"section_index": idx}))

        stored_records: List[Dict[str, Any]] = []
        for loc, raw_text, cmeta in entries[:max_items]:
            if detect_sensitive_content(raw_text):
                logger.info("Skipping sensitive document chunk %s#%s during ingestion", source_label, loc)
                continue
            clean_text = sanitize_memory_text(raw_text).strip()
            if not clean_text:
                continue
            prefixed_content = f"[{source_label} | {loc}] {clean_text}"[:1800]
            suffix = f"@{sha_prefix}" if sha_prefix else ""
            max_prefix = 100 - len(suffix)
            base_src = f"{source_label}#{loc}"
            if len(base_src) > max_prefix:
                digest = hashlib.sha256(base_src.encode("utf-8")).hexdigest()[:8]
                keep = max(0, max_prefix - len(digest) - 1)
                base_src = f"{base_src[:keep]}_{digest}" if keep > 0 else digest[:max_prefix]
            source_id = f"{base_src}{suffix}"[:100]
            kg_info = extract_knowledge_triples(
                prefixed_content,
                memory_type="semantic",
                project_tag=project_tag,
            )
            item = await self.repo.store(
                account_id=acc,
                owner_id=own,
                memory_type=MemoryType.SEMANTIC,
                content=prefixed_content,
                confidence=0.88,
                importance=0.72,
                sensitivity="internal",
                source_type="document",
                source_id=source_id,
            )
            extra_meta: Dict[str, Any] = {
                "source_label": source_label,
                "locator": loc,
                "format": fmt_val,
                "converter_engine": engine_val,
                "source_sha256": source_sha256,
                "source_url": source_url,
                "trust_level": "untrusted_document",
                "chunk_metadata": cmeta,
                "entities": kg_info.get("entities", []),
                "triples": kg_info.get("triples", []),
                "hub_key": kg_info.get("hub_key"),
                "filter_category": kg_info.get("filter_category"),
            }
            await self.consolidator._set_extra_fields(item.id, project_tag, extra_meta)
            await self._best_effort_embed_memory(
                account_id=acc,
                owner_id=own,
                memory_id=str(item.id),
                content=prefixed_content,
            )
            try:
                await self.kg_engine.cognify_item(account_id=acc, owner_id=own, item=item)
            except Exception as exc:
                logger.debug("Ignored error in ingest_parsed_document: %s", exc)
            stored_records.append(
                {
                    "memory_id": str(item.id),
                    "locator": loc,
                    "source_id": source_id,
                    "content": prefixed_content,
                }
            )
        return stored_records

    async def apply_inline_memory_edits(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        text: str,
    ) -> tuple[str, List[Dict[str, Any]]]:
        """Parse and execute real-time Hermes <memory_edit .../> tags from LLM generation, stripping raw tags."""
        if not text or "<memory_edit" not in text.lower():
            return text, []
        applied: List[Dict[str, Any]] = []
        matches = list(_INLINE_MEMORY_EDIT_RE.finditer(text))
        for m in matches:
            attrs_raw = m.group(1) or ""
            attrs: Dict[str, str] = {}
            for am in _ATTR_RE.finditer(attrs_raw):
                key = am.group(1).strip().lower()
                val = am.group(2) if am.group(2) is not None else (am.group(3) or "")
                attrs[key] = val
            action = attrs.get("action", "core_append")
            content = attrs.get("content", "")
            if not content and action == "core_append":
                continue
            try:
                res = await self.execute_self_edit(
                    account_id=account_id,
                    owner_id=owner_id,
                    action=action,
                    block=attrs.get("block", "human"),
                    content=content,
                    old_content=attrs.get("old_content"),
                    memory_type=attrs.get("memory_type", "semantic"),
                    project_tag=attrs.get("project_tag"),
                    relation_target=attrs.get("relation_target"),
                    relation_type=attrs.get("relation_type", "relates_to"),
                )
                applied.append(res)
            except Exception as exc:
                logger.debug("Inline memory self-edit skipped safely: %s", exc)

        cleaned = _INLINE_MEMORY_EDIT_RE.sub("", text)
        return cleaned, applied

    @staticmethod
    def _memory_subject_tokens(text: str) -> List[str]:
        stop = {
            "forget", "remember", "where", "what", "when", "which", "who", "is", "are", "was", "were",
            "my", "the", "a", "an", "it", "this", "that", "in", "at", "on", "to", "from", "of", "for",
            "memory", "memories", "about", "location", "path", "folder", "please", "now", "still",
        }
        tokens = [t.lower() for t in re.findall(r"[A-Za-z0-9_]+", text or "") if len(t) >= 2]
        filtered = [t for t in tokens if t not in stop]
        return filtered or tokens

    @staticmethod
    def _text_matches_subject(candidate_text: str, query: str, tokens: List[str]) -> bool:
        low = (candidate_text or "").lower()
        if not low:
            return False
        q_clean = (query or "").strip().lower()
        if q_clean and len(q_clean) >= 4 and q_clean in low:
            return True
        if not tokens:
            return False
        matched = sum(1 for tok in tokens if tok in low)
        return matched == len(tokens) or (len(tokens) >= 2 and matched >= max(2, len(tokens) - 1))

    async def preview_forget_memories(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        query: str,
    ) -> Dict[str, Any]:
        """Return matching active MemoryItems and profile lines without deleting anything."""
        acc, own = str(account_id), str(owner_id)
        tokens = self._memory_subject_tokens(query)
        matched_items: List[Dict[str, str]] = []
        items = await self.repo.list_by_scope(acc, own, limit=200)
        for item in items:
            if self._text_matches_subject(item.content or "", query, tokens):
                matched_items.append({"id": str(item.id), "content": str(item.content or "")})

        matched_profile_lines: List[str] = []
        profile, _ = await self.profile_service.get_profile(acc, own)
        for _bname, btext in list((getattr(profile, "core_memory_blocks", None) or {}).items()):
            if not btext:
                continue
            for ln in btext.splitlines():
                if self._text_matches_subject(ln, query, tokens):
                    matched_profile_lines.append(ln.strip())
        for attr in ("explicit_facts", "active_projects", "explicit_interests", "preferred_workflows"):
            vals = getattr(profile, attr, None)
            if isinstance(vals, list) and vals:
                for v in vals:
                    if self._text_matches_subject(str(v), query, tokens):
                        matched_profile_lines.append(str(v))

        return {
            "query": query,
            "matched_items": matched_items,
            "matched_profile_lines": matched_profile_lines,
            "total_matches": len(matched_items) + len(matched_profile_lines),
        }

    def get_pending_forget(self, *, account_id: Union[UUID, str], conversation_id: str = "default") -> Optional[Dict[str, Any]]:
        return self._pending_forget_confirmations.get((str(account_id), (conversation_id or "default").strip() or "default"))

    def cancel_pending_forget(self, *, account_id: Union[UUID, str], conversation_id: str = "default") -> bool:
        key = (str(account_id), (conversation_id or "default").strip() or "default")
        return self._pending_forget_confirmations.pop(key, None) is not None

    async def confirm_pending_forget(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        conversation_id: str = "default",
    ) -> Dict[str, Any]:
        """Execute a staged forget confirmation once, deleting only the previewed memories."""
        acc, own = str(account_id), str(owner_id)
        key = (acc, (conversation_id or "default").strip() or "default")
        pending = self._pending_forget_confirmations.pop(key, None)
        if not pending:
            return {"deleted_ids": [], "deleted_count": 0, "profile_updated": False}

        target_ids = {str(it["id"]) for it in (pending.get("matched_items") or []) if it.get("id")}
        deleted_ids: List[str] = []
        items = await self.repo.list_by_scope(acc, own, limit=200)
        for item in items:
            if str(item.id) in target_ids:
                await self.repo.delete(account_id=acc, owner_id=own, memory_id=item.id)
                deleted_ids.append(str(item.id))

        target_lines = set(pending.get("matched_profile_lines") or [])
        profile_updated = False
        if target_lines:
            profile, _ = await self.profile_service.get_profile(acc, own)
            for bname, btext in list((getattr(profile, "core_memory_blocks", None) or {}).items()):
                if not btext:
                    continue
                kept_lines = [ln for ln in btext.splitlines() if ln.strip() not in target_lines]
                new_btext = "\n".join(kept_lines).strip()
                if new_btext != btext.strip():
                    profile.core_memory_blocks[bname] = new_btext
                    profile_updated = True
            for attr in ("explicit_facts", "active_projects", "explicit_interests", "preferred_workflows"):
                vals = getattr(profile, attr, None)
                if isinstance(vals, list) and vals:
                    kept = [v for v in vals if str(v) not in target_lines]
                    if len(kept) != len(vals):
                        setattr(profile, attr, kept)
                        profile_updated = True
            if profile_updated:
                await self.profile_service.save_profile(acc, own, profile)

        return {
            "deleted_ids": deleted_ids,
            "deleted_count": len(deleted_ids),
            "profile_updated": profile_updated,
        }

    async def forget_memories_matching(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        query: str,
        update_profile: bool = True,
    ) -> Dict[str, Any]:
        """Hard-delete matching active MemoryItems and scrub matching facts/core-block lines from PersonalProfile."""
        acc, own = str(account_id), str(owner_id)
        tokens = self._memory_subject_tokens(query)
        deleted_ids: List[str] = []
        items = await self.repo.list_by_scope(acc, own, limit=200)
        for item in items:
            if self._text_matches_subject(item.content or "", query, tokens):
                await self.repo.delete(account_id=acc, owner_id=own, memory_id=item.id)
                deleted_ids.append(str(item.id))

        profile_updated = False
        if update_profile:
            profile, _ = await self.profile_service.get_profile(acc, own)
            for bname, btext in list((getattr(profile, "core_memory_blocks", None) or {}).items()):
                if not btext:
                    continue
                kept_lines = [
                    ln for ln in btext.splitlines()
                    if not self._text_matches_subject(ln, query, tokens)
                ]
                new_btext = "\n".join(kept_lines).strip()
                if new_btext != btext.strip():
                    profile.core_memory_blocks[bname] = new_btext
                    profile_updated = True
            for attr in ("explicit_facts", "active_projects", "explicit_interests", "preferred_workflows"):
                vals = getattr(profile, attr, None)
                if isinstance(vals, list) and vals:
                    kept = [v for v in vals if not self._text_matches_subject(str(v), query, tokens)]
                    if len(kept) != len(vals):
                        setattr(profile, attr, kept)
                        profile_updated = True
            if profile_updated:
                await self.profile_service.save_profile(acc, own, profile)

        return {
            "deleted_ids": deleted_ids,
            "deleted_count": len(deleted_ids),
            "profile_updated": profile_updated,
        }

    async def update_memory_fact(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        subject_query: str,
        new_content: str,
    ) -> Dict[str, Any]:
        """Supersede any matching prior memory and persist the updated fact to SQL + profile."""
        acc, own = str(account_id), str(owner_id)
        clean_new = sanitize_memory_text(new_content or "").strip()
        if not clean_new or detect_sensitive_content(clean_new):
            return {"updated": False}
        forget_res = await self.forget_memories_matching(
            account_id=acc,
            owner_id=own,
            query=subject_query,
            update_profile=True,
        )
        item = await self.repo.store(
            account_id=acc,
            owner_id=own,
            memory_type=MemoryType.SEMANTIC,
            content=clean_new,
            confidence=0.95,
            importance=0.9,
            sensitivity="internal",
            source_type="explicit_user_memory",
        )
        await self._best_effort_embed_memory(account_id=acc, owner_id=own, memory_id=str(item.id), content=clean_new)
        await self.profile_service.update_core_block(
            acc,
            own,
            block="human",
            action="append",
            content=clean_new,
        )
        return {
            "updated": True,
            "memory_id": str(item.id),
            "superseded_count": forget_res["deleted_count"],
        }

    async def _apply_explicit_turn_memory_directives(
        self,
        *,
        account_id: str,
        owner_id: str,
        message: str,
        history: Optional[List[Dict[str, Any]]] = None,
        conversation_id: Optional[str] = None,
    ) -> Optional[Dict[str, Any]]:
        """Synchronously apply explicit remember/move directives, and stage ask-first confirmation for forget."""
        msg = (message or "").strip()
        if not msg:
            return None

        # 1. Explicit forget (strict imperative only — never match "don't forget to..." or "I forget how...")
        has_negated_or_narrative_forget = bool(
            re.search(r"\b(?:don'?t|do\s+not|never|try\s+not\s+to|not\s+to)\s+forget\b", msg, re.IGNORECASE)
            or re.search(
                r"\b(?:i|we|he|she|they|people)\s+(?:always|often|usually|sometimes|constantly|frequently|"
                r"keep|tend\s+to|might|may|could|would|will|can'?t|did|didn'?t|almost|nearly|just)?\s*"
                r"(?:forget|forgot|forgetting)\b",
                msg,
                re.IGNORECASE,
            )
            or re.search(r"\bforget\s+(?:to|how)\b", msg, re.IGNORECASE)
        )
        m_forget = (
            None
            if has_negated_or_narrative_forget
            else re.match(
                r"^\s*(?:(?:hey\s+sunday|sunday)[,:\s]+)?"
                r"(?:(?:please|can\s+you|could\s+you|would\s+you|go\s+ahead\s+and)\s+)*"
                r"(?:forget\s+(?:where\s+|what\s+|that\s+|about\s+|everything\s+about\s+|all\s+about\s+)?(?!to\s+|how\s+)"
                r"|(?:erase|delete|remove|clear|wipe|drop)\s+(?:your\s+|my\s+|the\s+)?memor(?:y|ies)\s+(?:of|about|for|that|where)\s+)"
                r"([^.?!\n]{2,120})(?:[.!?]|$)",
                msg,
                re.IGNORECASE,
            )
        )
        if m_forget:
            subj = m_forget.group(1).strip()
            subj_low = subj.lower()
            if subj_low in {"it", "it is", "that", "that is", "this", "where it is"} and history:
                for turn in reversed(history[-6:]):
                    if turn.get("role") == "user" and "forget" not in str(turn.get("content", "")).lower():
                        subj = str(turn.get("content", ""))[:120]
                        break
            preview = await self.preview_forget_memories(account_id=account_id, owner_id=owner_id, query=subj)
            if preview["total_matches"] == 0:
                return {"action": "no_matching_memories", "query": subj, "prompt": f"I don't have any stored memories matching '{subj}'."}
            conv_key = (conversation_id or "default").strip() or "default"
            self._pending_forget_confirmations[(str(account_id), conv_key)] = preview
            lines = [f"- {it['content']}" for it in preview["matched_items"][:10]]
            for pl in preview["matched_profile_lines"][:5]:
                line_s = f"- {pl}"
                if line_s not in lines:
                    lines.append(line_s)
            prompt_txt = (
                "The following saved memory item(s) will be permanently removed:\n"
                + "\n".join(lines)
                + "\n\nReply **yes** to permanently remove these memories, or **no** to keep them."
            )
            return {
                "action": "confirm_forget",
                "query": subj,
                "matched_items": preview["matched_items"],
                "matched_profile_lines": preview["matched_profile_lines"],
                "prompt": prompt_txt,
            }

        # 2. Explicit move/update ("I moved it to X" or "I moved my demo project to X")
        m_move = re.search(
            r"\b(?:i\s+moved|moved|relocated|changed|updated)\s+(it|that|my\s+[\w\s-]{2,40}?)\s+to\s+([^\n.!?]{2,180})",
            msg,
            re.IGNORECASE,
        )
        if m_move:
            subj_raw = m_move.group(1).strip()
            new_val = m_move.group(2).strip()
            subject = subj_raw
            if subj_raw.lower() in {"it", "that"}:
                resolved_subject = None
                for turn in reversed(history or []):
                    t_txt = str(turn.get("content") or "")
                    m_prev = re.search(r"\b(my\s+[\w\s-]{2,40}?)\s+(?:is\s+in|is\s+at|lives\s+at)\b", t_txt, re.IGNORECASE)
                    if m_prev:
                        resolved_subject = m_prev.group(1).strip()
                        break
                if resolved_subject is None:
                    existing = await self.repo.list_by_scope(account_id, owner_id, limit=20)
                    for it in existing:
                        m_ex = re.search(r"\b(my\s+[\w\s-]{2,40}?)\s+(?:is\s+in|is\s+at)\b", it.content or "", re.IGNORECASE)
                        if m_ex:
                            resolved_subject = m_ex.group(1).strip()
                            break
                subject = resolved_subject or "demo project"
            await self.update_memory_fact(
                account_id=account_id,
                owner_id=owner_id,
                subject_query=subject,
                new_content=f"{subject} is in {new_val}",
            )
            return

        # 3. Explicit remember ("Remember my demo project is in X")
        m_rem = re.match(r"^\s*(?:please\s+)?remember\s+(?:that\s+)?(.+?)[.!?]*$", msg, re.IGNORECASE)
        if m_rem:
            fact = m_rem.group(1).strip()
            m_loc = re.match(r"^(my\s+[\w\s-]{2,40}?)\s+(?:is\s+in|is\s+at)\s+(.+)$", fact, re.IGNORECASE)
            subj = m_loc.group(1).strip() if m_loc else fact[:60]
            await self.update_memory_fact(
                account_id=account_id,
                owner_id=owner_id,
                subject_query=subj,
                new_content=fact,
            )
            return None

        # 4. Explicit behavioral correction ("Don't open VS Code for that", "Never use X", etc.)
        saved_pref = await self.extract_and_save_correction_preference(
            account_id=account_id,
            owner_id=owner_id,
            message=msg,
            history=history,
        )
        if saved_pref is not None:
            return {"action": "preference_saved", "preference": saved_pref}
        return None
