"""Cognee-style Knowledge Graph Engine (ECL: Extract, Cognify, Link & GraphRAG Traversal).

Synthesizes structured entity-relationship triples, categorizes knowledge into radial
cobweb hubs, persists graph edges in SQL `memory_relations`, and performs 1-to-2 hop
associative expansion for retrieval and the UI Memory Graph visualizer.
"""

from __future__ import annotations

from datetime import datetime, timezone
import json
import logging
import re
from typing import Any, Dict, List, Optional, Sequence, Set, Tuple, Union
from uuid import UUID

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sunday.intelligence.task_classifier import PrivacyLevel
from sunday.memory.extraction import extract_entities_regex
from sunday.memory.models import MemoryItem, MemoryRelation, MemoryStatus
from sunday.memory.personal_profile import sanitize_profile
from sunday.memory.privacy import get_allowed_sensitivities

logger = logging.getLogger("sunday.memory.knowledge_graph")

HUB_DEFINITIONS: List[Dict[str, str]] = [
    {"id": "hub:projects", "key": "Projects", "category": "Project", "theme": "cyan", "icon": "code"},
    {"id": "hub:interests", "key": "Interests", "category": "Topic", "theme": "cyan", "icon": "heart"},
    {"id": "hub:academics", "key": "Academics", "category": "Topic", "theme": "cyan", "icon": "graduation"},
    {"id": "hub:personal", "key": "Personal", "category": "Person", "theme": "cyan", "icon": "user"},
    {"id": "hub:preferences", "key": "Preferences", "category": "Goal", "theme": "orange", "icon": "sliders"},
    {"id": "hub:tech_tools", "key": "Tech & Tools", "category": "Topic", "theme": "cyan", "icon": "layers"},
]

_TECH_KEYWORDS = (
    "fastapi", "ollama", "playwright", "python", "typescript", "react", "tauri", "rust",
    "sqlite", "postgres", "pgvector", "docker", "three.js", "whisper", "kokoro", "qwen",
    "sensenova", "grok", "deepseek", "gemini", "llm", "local llm", "ai agent", "automation",
    "uia", "ocr", "rapidocr", "vite", "tailwind", "uvicorn", "cuda", "rocm", "amd",
    "graphrag", "knowledge graph", "retrieval-augmented", "backend engineering", "apis",
    "tool calling", "model orchestration", "local-first", "security", "privacy",
)
_ACADEMIC_KEYWORDS = (
    "semester", "assignment", "mini project", "exam", "course", "university", "college",
    "homework", "thesis", "grade", "syllabus", "lecture", "class", "study",
)
_PERSONAL_KEYWORDS = (
    "diet", "fitness", "workout", "expense", "budget", "routine", "health", "sleep",
    "family", "friend", "birthday", "home", "live in", "based in", "name is", "call me",
    "creator and owner", "core identity", "values technical independence", "privacy, reliability, and control",
    "active role in software", "third-party assistants",
)
_INTEREST_KEYWORDS = (
    "interest", "hobby", "like to explore", "curious about", "ai agents", "local llms",
    "automation", "robotics", "music", "gaming", "reading", "photography", "movie",
    "artificial intelligence", "large language models", "agentic workflows", "working-memory",
    "long-term memory",
)
_PROJECT_KEYWORDS = (
    "sunday", "memorymind", "project", "building", "working on", "developing", "repo",
    "codebase", "app", "worker", "milestone", "phase", "cognitive architecture", "windows device worker",
)
_PREF_KEYWORDS = (
    "prefer", "prefers", "concise", "direct", "minimal", "monochrome", "ui / ux", "ui/ux",
    "style", "always", "never", "theme", "dark theme", "tone", "workflow", "dark mode",
    "dislikes", "clutter", "clean layout", "root causes", "regression checks", "typography",
)

_BUCKET_TO_HUB: Dict[str, Tuple[str, str]] = {
    "communication_preferences": ("Preferences", "Person"),
    "preferred_workflows": ("Preferences", "Goal"),
    "long_term_goals": ("Preferences", "Goal"),
    "active_projects": ("Projects", "Project"),
    "explicit_interests": ("Interests", "Topic"),
    "technical_expertise": ("Tech & Tools", "Topic"),
    "explicit_facts": ("Personal", "Person"),
    "frequent_topics": ("Academics", "Topic"),
}


def classify_hub_key(
    content: str,
    memory_type: str = "semantic",
    project_tag: Optional[str] = None,
    entities: Optional[Sequence[str]] = None,
    profile_bucket: Optional[str] = None,
) -> Tuple[str, str]:
    """Classify a memory item into a primary UI Hub key and high-level filter category."""
    if profile_bucket and profile_bucket in _BUCKET_TO_HUB:
        return _BUCKET_TO_HUB[profile_bucket]

    low = (content or "").lower()
    mtype = (memory_type or "semantic").lower()

    if mtype in {"preference", "procedural"} or any(k in low for k in _PREF_KEYWORDS):
        return "Preferences", "Goal" if "goal" in low or mtype == "procedural" else "Person"
    if any(k in low for k in _ACADEMIC_KEYWORDS):
        return "Academics", "Topic"
    if any(k in low for k in _PERSONAL_KEYWORDS):
        return "Personal", "Person"
    if any(k in low for k in _INTEREST_KEYWORDS):
        return "Interests", "Topic"
    if any(k in low for k in _TECH_KEYWORDS) and not project_tag:
        return "Tech & Tools", "Topic"
    if project_tag or any(k in low for k in _PROJECT_KEYWORDS):
        return "Projects", "Project"
    if mtype == "working" or any(k in low for k in ("goal", "aiming", "plan to", "want to")):
        return "Preferences", "Goal"
    if entities:
        for ent in entities:
            if ent.lower() in _TECH_KEYWORDS:
                return "Tech & Tools", "Topic"
    return "Personal", "Person"


def classify_sub_cluster(content: str, hub_key: str) -> str:
    """Assign a clean Level-2 sub-cluster label under a domain hub for hierarchical graph expansion."""
    low = (content or "").lower()
    if hub_key == "Projects":
        if re.match(r"^(?:Architecture Relationships|.*?\*\*(?:contains|coordinates|controls|uses|authorizes|dispatches|communicates|connects|enforces)\*\*)", content or "", re.I) or "->" in _short_label(content) or "→" in _short_label(content):
            return "System Links"
        if any(k in low for k in ("version 2.", "planned", "future", "reusable skills", "background scheduler", "dedicated research", "should become")):
            return "Roadmap & Versions"
        if any(k in low for k in ("desktop application", "mobile pwa", "client authority", "tauri", "react")):
            return "Clients & UI"
        return "Core Architecture"
    if hub_key == "Interests":
        if any(k in low for k in ("knowledge graph", "graphrag", "long-term memory", "working-memory", "retrieval")):
            return "Memory & Graphs"
        if any(k in low for k in ("security", "privacy", "local-first")):
            return "Privacy & Local AI"
        return "AI & Agents"
    if hub_key == "Tech & Tools":
        if any(k in low for k in ("postgresql", "pgvector", "alembic", "memory service", "knowledge graph", "working memory", "archival memory", "artifact", "event stream")):
            return "Memory & Data"
        if any(k in low for k in ("modelgateway", "provider", "modelcatalog", "modelrouter", "taskclassifier", "routing", "ollama", "sensenova", "anthropic")):
            return "Model Intelligence"
        if any(k in low for k in ("tool", "capability", "permission broker", "device worker", "device protocol", "durableencrypted", "execution")):
            return "Tools & Worker"
        return "Languages & APIs"
    if hub_key == "Preferences":
        if any(k in low for k in ("autonomy", "offline lock", "operating modes", "security components", "restricted")):
            return "Autonomy & Security"
        if any(k in low for k in ("interface", "layout", "typography", "dark theme", "aesthetics", "gradient", "clutter", "ui", "design")):
            return "Design & UI"
        return "Working Style"
    if hub_key == "Academics":
        return "Courses & Study"
    if any(k in low for k in ("creator", "owner", "name is", "farhan", "privacy, reliability")):
        return "Identity & Values"
    return "Personal Context"


def extract_knowledge_triples(
    text: str,
    *,
    subject_name: str = "User",
    memory_type: str = "semantic",
    project_tag: Optional[str] = None,
    profile_bucket: Optional[str] = None,
) -> Dict[str, Any]:
    """Extract Cognee-style (subject, predicate, object, category) triples and entities deterministically."""
    clean = (text or "").strip()
    if not clean:
        return {"entities": [], "triples": [], "hub_key": "Personal", "filter_category": "Person"}

    entities = extract_entities_regex(clean)
    low = clean.lower()

    # Catch well-known lowercase/multi-word tech & concept terms missed by proper-noun regex
    extra_entities: List[str] = []
    tech_display = {
        "fastapi": "FastAPI",
        "ollama": "Ollama",
        "playwright": "Playwright",
        "python": "Python",
        "typescript": "TypeScript",
        "react": "React",
        "tauri": "Tauri",
        "sqlite": "SQLite",
        "postgresql": "PostgreSQL",
        "pgvector": "pgvector",
        "sunday": "Sunday",
        "graphrag": "GraphRAG",
        "knowledge graph": "Knowledge Graphs",
        "ai agents": "AI Agents",
        "autonomous agent": "Autonomous Agents",
        "agentic workflows": "Agentic Workflows",
        "large language models": "Large Language Models",
        "local llms": "Local LLMs",
        "local-first": "Local-First",
        "automation": "Automation",
        "dark themes": "Dark Themes",
        "minimal design": "Minimal Design",
        "monochrome ui": "Monochrome UI",
    }
    seen_low = {e.lower() for e in entities}
    for kw, label in tech_display.items():
        if kw in low and kw not in seen_low and label.lower() not in seen_low:
            extra_entities.append(label)
            seen_low.add(kw)
            seen_low.add(label.lower())
    all_entities = list(entities) + extra_entities

    hub_key, filter_cat = classify_hub_key(
        clean,
        memory_type=memory_type,
        project_tag=project_tag,
        entities=all_entities,
        profile_bucket=profile_bucket,
    )

    triples: List[Dict[str, Any]] = []
    clean_no_md = clean.replace("**", "").replace("`", "")

    # Detect explicit component subject prefix (e.g., "Sunday Core: ..." or "Cloud API: ...")
    triple_subject = subject_name
    if ":" in clean_no_md:
        pfx, _ = clean_no_md.split(":", 1)
        pfx_s = pfx.strip()
        if (
            2 <= len(pfx_s) <= 36
            and pfx_s.lower()
            not in {
                "user fact", "user preference", "user communication preference",
                "user correction/feedback", "user goal", "temporary context",
                "project context", "milestone/resolution", "farhan", "user",
            }
        ):
            triple_subject = pfx_s

    def _add_triple(subj: str, pred: str, obj: str, category: str = filter_cat, confidence: float = 0.85) -> None:
        s = subj.replace("**", "").strip()[:80]
        p = re.sub(r"\s+", "_", pred.replace("**", "").strip().lower())[:60]
        o = obj.replace("**", "").strip()[:120]
        if not s or not p or not o:
            return
        for existing in triples:
            if existing["subject"].lower() == s.lower() and existing["predicate"] == p and existing["object"].lower() == o.lower():
                return
        triples.append({
            "subject": s,
            "predicate": p,
            "object": o,
            "category": category,
            "confidence": confidence,
        })

    # Explicit relational statement parsing (e.g. "Sunday Core **contains** the Orchestrator." or "Cognitive Core uses Memory Service")
    m_bold_rel = re.match(
        r"^([A-Z][A-Za-z0-9 _.-]{1,42}?)\s+\*\*([a-zA-Z _-]{2,42})\*\*\s+(?:the\s+|a\s+|an\s+)?(.+?)\.?$",
        clean,
    )
    if m_bold_rel:
        _add_triple(m_bold_rel.group(1), m_bold_rel.group(2), m_bold_rel.group(3), "Project", 0.96)
    else:
        m_verb_rel = re.match(
            r"^([A-Z][A-Za-z0-9 _.-]{1,42}?)\s+(contains|coordinates|controls|uses|requests inference through|proposes actions to|authorizes|dispatches|communicates with|connects|enforces|is planned to communicate with)\s+(?:the\s+|a\s+|an\s+)?(.+?)\.?$",
            clean_no_md,
            re.IGNORECASE,
        )
        if m_verb_rel:
            _add_triple(m_verb_rel.group(1), m_verb_rel.group(2), m_verb_rel.group(3), "Project", 0.92)

    if project_tag and triple_subject == subject_name:
        _add_triple(subject_name, "works_on_project", project_tag, "Project", 0.92)
    elif project_tag and triple_subject != project_tag:
        _add_triple(triple_subject, "part_of", project_tag, "Project", 0.88)

    m_pref = re.search(r"\b(?:i\s+prefer|prefer|like|love)\s+([^.,;\n]{3,60})", clean_no_md, re.I)
    if m_pref:
        _add_triple(subject_name, "prefers", m_pref.group(1).strip(), "Person", 0.9)

    m_goal = re.search(r"\b(?:goal\s+is|plan\s+to|want\s+to|aiming\s+to)\s+([^.,;\n]{4,70})", clean_no_md, re.I)
    if m_goal:
        _add_triple(subject_name, "pursues_goal", m_goal.group(1).strip(), "Goal", 0.88)

    m_using = re.search(r"\b(?:built\s+with|using|built\s+using)\s+([A-Za-z0-9_+.\-/ ]{2,45})", clean_no_md, re.I)
    if m_using:
        _add_triple(triple_subject if triple_subject != subject_name else (project_tag or subject_name), "uses_tech", m_using.group(1).strip(), "Topic", 0.88)

    if not m_bold_rel:
        for ent in all_entities[:6]:
            ent_clean = ent.replace("**", "").strip()
            if not ent_clean or ent_clean.lower() in {triple_subject.lower(), (project_tag or "").lower()}:
                continue
            ent_hub, ent_cat = classify_hub_key(ent_clean, memory_type=memory_type, project_tag=None)
            if ent_hub == "Tech & Tools":
                _add_triple(triple_subject, "uses_tool", ent_clean, "Topic", 0.84)
            elif ent_hub == "Projects":
                _add_triple(triple_subject, "relates_to", ent_clean, "Project", 0.86)
            elif ent_hub == "Interests":
                _add_triple(triple_subject, "interested_in", ent_clean, "Topic", 0.82)
            elif ent_hub == "Academics":
                _add_triple(triple_subject, "studies", ent_clean, "Topic", 0.82)
            elif triple_subject != subject_name:
                _add_triple(triple_subject, "references", ent_clean, ent_cat, 0.80)

    if not triples:
        short_val = clean_no_md.split(":", 1)[-1].strip()[:60]
        _add_triple(triple_subject, f"has_{hub_key.lower().replace(' ', '_').replace('&', 'and')}", short_val, filter_cat, 0.75)

    return {
        "entities": [e.replace("**", "").strip() for e in all_entities if e.replace("**", "").strip()][:12],
        "triples": triples[:10],
        "hub_key": hub_key,
        "filter_category": filter_cat,
    }


_GENERIC_PREFIXES = {
    "user fact", "user preference", "user communication preference",
    "user correction/feedback", "user goal", "temporary context",
    "project context", "milestone/resolution", "farhan", "sunday",
}


def _short_label(content: str, project_tag: Optional[str] = None, entities: Optional[Sequence[str]] = None) -> str:
    """Create a crisp, distinctive node pill label preserving component headings & relationship pairs."""
    text = (content or "").replace("**", "").replace("`", "").strip()
    m_rel = re.match(
        r"^([A-Z][A-Za-z0-9 _.-]{1,28}?)\s+(?:contains|coordinates|controls|uses|requests inference through|proposes actions to|authorizes|dispatches|communicates with|connects|enforces|is planned to communicate with)\s+(?:the\s+|a\s+|an\s+)?([A-Z][A-Za-z0-9 _.-]{1,30}?)\.?$",
        text,
        re.IGNORECASE,
    )
    if m_rel:
        pair = f"{m_rel.group(1).strip()} → {m_rel.group(2).strip()}"
        return pair[:27].rstrip() + ("..." if len(pair) > 27 else "")

    if ":" in text:
        prefix, rest = text.split(":", 1)
        pfx_clean = prefix.strip()
        if 2 <= len(pfx_clean) <= 32 and pfx_clean.lower() not in _GENERIC_PREFIXES:
            return pfx_clean[:28] + ("..." if len(pfx_clean) > 28 else "")
        if len(pfx_clean) <= 30 and rest.strip():
            text = rest.strip()
    text = text.rstrip(".")
    text = re.sub(
        r"^(?:User\s+(?:is|prefers|wants|takes|values|dislikes)|Prefers|Wants\s+to|Values|Dislikes|Expects|Avoids?|Takes\s+an\s+active\s+role\s+in|Designed\s+to|Should\s+become\s+(?:a|an)?|Must\s+maintain\s+(?:one)?|Includes|Combines)\s+",
        "",
        text,
        flags=re.IGNORECASE,
    ).strip()
    text = re.sub(r"^(?:a|an|the)\s+", "", text, flags=re.IGNORECASE).strip()

    words = [w.strip(",;:") for w in text.split() if w.strip(",;:")]
    picked = words[:4] if len(words) >= 4 else words
    dangling = {
        "and", "or", "a", "an", "the", "to", "with", "of", "in", "on", "for",
        "as", "are", "is", "that", "be", "which", "who", "can", "will",
        "should", "must", "rather", "than", "wants",
    }
    while len(picked) > 1 and picked[-1].lower() in dangling:
        picked.pop()

    snippet = " ".join(picked)
    if len(snippet) > 28 and len(picked) > 2:
        picked = picked[:3]
        while len(picked) > 1 and picked[-1].lower() in dangling:
            picked.pop()
        snippet = " ".join(picked)
    if len(snippet) > 28:
        snippet = snippet[:25].rstrip(",;:") + "..."
    return snippet or (project_tag or "Memory")


class KnowledgeGraphEngine:
    """Cognee-inspired Extract-Cognify-Link graph engine backed by Sunday's SQL store."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        repo: Any,
        profile_service: Any,
    ) -> None:
        self.session_factory = session_factory
        self.repo = repo
        self.profile_service = profile_service

    @staticmethod
    def _parse_item_meta(item: MemoryItem) -> Dict[str, Any]:
        try:
            meta = json.loads(item.metadata_json or "{}")
            return meta if isinstance(meta, dict) else {}
        except Exception:
            return {}

    @staticmethod
    def _item_title(item: MemoryItem) -> str:
        c = (item.content or "").replace("**", "").strip()
        return c.split(":", 1)[0].strip().lower() if ":" in c else ""

    @classmethod
    def _extract_item_entities_cached(cls, item: MemoryItem, meta: Optional[Dict[str, Any]] = None) -> Set[str]:
        m = meta if meta is not None else cls._parse_item_meta(item)
        cached = m.get("entities")
        if isinstance(cached, list) and cached:
            return {str(e).lower() for e in cached if e}
        return {e.lower() for e in extract_entities_regex(item.content)}

    def _compute_item_cognification(
        self,
        *,
        item: MemoryItem,
        peer_items: Sequence[MemoryItem],
        title_to_peer: Dict[str, MemoryItem],
        peer_entities_by_id: Dict[str, Set[str]],
        now_iso: str,
    ) -> Tuple[Dict[str, Any], Dict[str, Any], List[Tuple[str, str, str, float]]]:
        """Compute updated metadata_json and candidate relation tuples for a MemoryItem."""
        meta = self._parse_item_meta(item)
        extracted = extract_knowledge_triples(
            item.content,
            memory_type=str(item.memory_type or "semantic"),
            project_tag=item.project_tag,
            profile_bucket=meta.get("profile_bucket"),
        )
        meta["entities"] = extracted["entities"]
        meta["triples"] = extracted["triples"]
        meta["hub_key"] = extracted["hub_key"]
        meta["filter_category"] = extracted["filter_category"]
        meta["cognified_at"] = now_iso

        pending_relations: List[Tuple[str, str, str, float]] = []
        links_created = 0

        # 1. Link explicit relationship triples directly between referenced component nodes
        for tr in extracted["triples"]:
            subj_low = str(tr.get("subject", "")).strip().lower()
            obj_low = str(tr.get("object", "")).strip().lower()
            pred_low = str(tr.get("predicate", "relates_to")).strip().lower()[:48]
            subj_peer = title_to_peer.get(subj_low)
            obj_peer = title_to_peer.get(obj_low)
            if subj_peer and obj_peer and subj_peer.id != obj_peer.id:
                pending_relations.append((str(subj_peer.id), pred_low, str(obj_peer.id), 0.95))
                links_created += 1
            elif obj_peer and obj_peer.id != item.id:
                pending_relations.append((str(item.id), pred_low, str(obj_peer.id), 0.9))
                links_created += 1

        # 2. Link shared entities & same-project peers
        item_entities = {e.lower() for e in extracted["entities"]}
        peer_entities_by_id[str(item.id)] = item_entities
        for peer in peer_items:
            if peer.id == item.id:
                continue
            rel_type: Optional[str] = None
            conf = 0.78

            peer_entities = peer_entities_by_id.get(str(peer.id))
            if peer_entities is None:
                peer_entities = self._extract_item_entities_cached(peer)
                peer_entities_by_id[str(peer.id)] = peer_entities
            overlap = item_entities & peer_entities
            if overlap:
                rel_type = "shares_entity"
                conf = min(0.95, 0.72 + 0.08 * len(overlap))
            elif item.project_tag and peer.project_tag and item.project_tag.lower() == peer.project_tag.lower():
                rel_type = "part_of_project"
                conf = 0.88
            elif extracted["hub_key"] and extracted["hub_key"].lower() in (peer.metadata_json or "").lower():
                if links_created == 0:
                    rel_type = "same_domain"
                    conf = 0.65

            if rel_type:
                pending_relations.append((str(item.id), rel_type, str(peer.id), conf))
                links_created += 1
                if links_created >= 6:
                    break

        return meta, extracted, pending_relations

    async def _ensure_relations_batch(
        self,
        relations: Sequence[Tuple[str, str, str, float]],
    ) -> int:
        """Persist missing MemoryRelation edges in a single SQL transaction."""
        candidates: List[Tuple[str, str, str, float]] = []
        seen_local: Set[Tuple[str, str, str]] = set()
        for src_id, rel_type, tgt_id, conf in relations:
            s, t = str(src_id), str(tgt_id)
            if s == t:
                continue
            key = (s, rel_type, t)
            if key not in seen_local:
                seen_local.add(key)
                candidates.append((s, rel_type, t, conf))
        if not candidates:
            return 0

        source_ids = list({c[0] for c in candidates})
        inserted = 0
        async with self.session_factory() as session:
            existing_rows = (
                await session.execute(
                    select(
                        MemoryRelation.source_memory_id,
                        MemoryRelation.relation_type,
                        MemoryRelation.target_memory_id,
                    ).where(MemoryRelation.source_memory_id.in_(source_ids))
                )
            ).all()
            existing_set = {(str(r[0]), str(r[1]), str(r[2])) for r in existing_rows}
            for s, rel_type, t, conf in candidates:
                if (s, rel_type, t) not in existing_set:
                    session.add(
                        MemoryRelation(
                            source_memory_id=s,
                            relation_type=rel_type,
                            target_memory_id=t,
                            confidence=conf,
                        )
                    )
                    existing_set.add((s, rel_type, t))
                    inserted += 1
            if inserted:
                await session.commit()
        return inserted

    async def cognify_item(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        item: MemoryItem,
        peer_items: Optional[Sequence[MemoryItem]] = None,
    ) -> Dict[str, Any]:
        """Extract entities/triples into item metadata and create associative MemoryRelation links."""
        acc, own = str(account_id), str(owner_id)
        if peer_items is None:
            peer_items = await self.repo.list_by_scope(acc, own, limit=120)

        title_to_peer: Dict[str, MemoryItem] = {}
        peer_entities_by_id: Dict[str, Set[str]] = {}
        for p in peer_items:
            t_low = self._item_title(p)
            if t_low and t_low not in title_to_peer:
                title_to_peer[t_low] = p

        async with self.session_factory() as session:
            db_item = await session.get(MemoryItem, item.id)
            if db_item is not None and db_item.account_id == acc and db_item.owner_id == own:
                if not item.project_tag and db_item.project_tag:
                    item.project_tag = db_item.project_tag
                base_meta = self._parse_item_meta(item)
                fresh_meta = self._parse_item_meta(db_item)
                merged_input = {**base_meta, **fresh_meta}
                item.metadata_json = json.dumps(merged_input)

        meta, extracted, pending_relations = self._compute_item_cognification(
            item=item,
            peer_items=peer_items,
            title_to_peer=title_to_peer,
            peer_entities_by_id=peer_entities_by_id,
            now_iso=datetime.now(timezone.utc).isoformat(),
        )
        meta_json = json.dumps(meta)
        item.metadata_json = meta_json

        async with self.session_factory() as session:
            db_item = await session.get(MemoryItem, item.id)
            if db_item is not None and db_item.account_id == acc and db_item.owner_id == own:
                latest_meta = self._parse_item_meta(db_item)
                latest_meta.update(meta)
                merged_json = json.dumps(latest_meta)
                db_item.metadata_json = merged_json
                item.metadata_json = merged_json
                await session.commit()

        await self._ensure_relations_batch(pending_relations)

        return {
            "memory_id": str(item.id),
            "entities": extracted["entities"],
            "triples": extracted["triples"],
            "hub_key": extracted["hub_key"],
            "links_created": len(pending_relations),
        }

    async def cognify_all(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
    ) -> Dict[str, Any]:
        """Run Cognee graph extraction & relation synthesis across all active memories in a single batched pass."""
        acc, own = str(account_id), str(owner_id)
        items = await self.repo.list_by_scope(acc, own, limit=150)
        if not items:
            return {"cognified_items": 0, "total_triples": 0, "links_created": 0}

        title_to_peer: Dict[str, MemoryItem] = {}
        peer_entities_by_id: Dict[str, Set[str]] = {}
        for p in items:
            t_low = self._item_title(p)
            if t_low and t_low not in title_to_peer:
                title_to_peer[t_low] = p
            peer_entities_by_id[str(p.id)] = self._extract_item_entities_cached(p)

        now_iso = datetime.now(timezone.utc).isoformat()
        total_triples = 0
        updated_meta_by_id: Dict[str, str] = {}
        all_pending_relations: List[Tuple[str, str, str, float]] = []

        for item in items:
            meta, extracted, pending_rels = self._compute_item_cognification(
                item=item,
                peer_items=items,
                title_to_peer=title_to_peer,
                peer_entities_by_id=peer_entities_by_id,
                now_iso=now_iso,
            )
            meta_json = json.dumps(meta)
            item.metadata_json = meta_json
            updated_meta_by_id[str(item.id)] = meta_json
            total_triples += len(extracted.get("triples") or [])
            all_pending_relations.extend(pending_rels)

        item_ids = list(updated_meta_by_id.keys())
        links_created = 0
        async with self.session_factory() as session:
            db_items = (
                await session.execute(
                    select(MemoryItem).where(
                        MemoryItem.id.in_(item_ids),
                        MemoryItem.account_id == acc,
                        MemoryItem.owner_id == own,
                    )
                )
            ).scalars().all()
            for db_it in db_items:
                db_it.metadata_json = updated_meta_by_id[str(db_it.id)]

            existing_rows = (
                await session.execute(
                    select(
                        MemoryRelation.source_memory_id,
                        MemoryRelation.relation_type,
                        MemoryRelation.target_memory_id,
                    ).where(MemoryRelation.source_memory_id.in_(item_ids))
                )
            ).all()
            seen_rels: Set[Tuple[str, str, str]] = {(str(r[0]), str(r[1]), str(r[2])) for r in existing_rows}

            for src_id, rel_type, tgt_id, conf in all_pending_relations:
                if src_id == tgt_id:
                    continue
                key = (src_id, rel_type, tgt_id)
                if key not in seen_rels:
                    seen_rels.add(key)
                    session.add(
                        MemoryRelation(
                            source_memory_id=src_id,
                            relation_type=rel_type,
                            target_memory_id=tgt_id,
                            confidence=conf,
                        )
                    )
                    links_created += 1

            await session.commit()

        return {
            "cognified_items": len(items),
            "total_triples": total_triples,
            "links_created": links_created,
        }

    async def _ensure_relation(
        self,
        source_id: str,
        relation_type: str,
        target_id: str,
        confidence: float = 0.8,
    ) -> None:
        await self._ensure_relations_batch([(str(source_id), relation_type, str(target_id), confidence)])

    async def expand_neighbors(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        seed_ids: Sequence[str],
        is_online_model: bool = False,
        task_privacy: Union[PrivacyLevel, str] = PrivacyLevel.INTERNAL,
        limit: int = 4,
    ) -> List[Tuple[MemoryItem, MemoryRelation]]:
        """Traverse 1-hop graph relations from seed memories within strict tenant & privacy scope."""
        if not seed_ids:
            return []
        acc, own = str(account_id), str(owner_id)
        allowed_sens = get_allowed_sensitivities(task_privacy=task_privacy, is_online_model=is_online_model)
        seed_set = {str(s) for s in seed_ids}
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)

        async with self.session_factory() as session:
            out_stmt = (
                select(MemoryRelation, MemoryItem)
                .join(MemoryItem, MemoryRelation.target_memory_id == MemoryItem.id)
                .where(
                    MemoryRelation.source_memory_id.in_(list(seed_set)),
                    MemoryItem.account_id == acc,
                    MemoryItem.owner_id == own,
                    MemoryItem.status == MemoryStatus.ACTIVE.value,
                    MemoryItem.sensitivity.in_(allowed_sens),
                    or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now_naive),
                )
                .order_by(MemoryRelation.confidence.desc())
                .limit(limit * 2)
            )
            in_stmt = (
                select(MemoryRelation, MemoryItem)
                .join(MemoryItem, MemoryRelation.source_memory_id == MemoryItem.id)
                .where(
                    MemoryRelation.target_memory_id.in_(list(seed_set)),
                    MemoryItem.account_id == acc,
                    MemoryItem.owner_id == own,
                    MemoryItem.status == MemoryStatus.ACTIVE.value,
                    MemoryItem.sensitivity.in_(allowed_sens),
                    or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now_naive),
                )
                .order_by(MemoryRelation.confidence.desc())
                .limit(limit * 2)
            )
            rows = list((await session.execute(out_stmt)).all()) + list((await session.execute(in_stmt)).all())

        seen_neighbors: Set[str] = set(seed_set)
        unique_neighbors: List[Tuple[MemoryItem, MemoryRelation]] = []
        for rel, item in rows:
            if item.id in seen_neighbors:
                continue
            seen_neighbors.add(item.id)
            unique_neighbors.append((item, rel))
            if len(unique_neighbors) >= limit:
                break
        return unique_neighbors

    async def build_memory_graph(
        self,
        *,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        query: Optional[str] = None,
        category_filter: Optional[str] = None,
        user_name: str = "Farhan",
    ) -> Dict[str, Any]:
        """Build radial cobweb Knowledge Graph + Hermes Working Memory Blocks for UI & GraphRAG inspection."""
        acc, own = str(account_id), str(owner_id)
        now_naive = datetime.now(timezone.utc).replace(tzinfo=None)

        async with self.session_factory() as session:
            items_stmt = (
                select(MemoryItem)
                .where(
                    MemoryItem.account_id == acc,
                    MemoryItem.owner_id == own,
                    MemoryItem.status == MemoryStatus.ACTIVE.value,
                    or_(MemoryItem.expires_at.is_(None), MemoryItem.expires_at > now_naive),
                )
                .order_by(MemoryItem.importance.desc(), MemoryItem.updated_at.desc())
                .limit(150)
            )
            items = list((await session.execute(items_stmt)).scalars().all())
            item_ids = {str(i.id) for i in items}

            relations: List[MemoryRelation] = []
            if item_ids:
                rel_stmt = select(MemoryRelation).where(
                    MemoryRelation.source_memory_id.in_(list(item_ids)),
                    MemoryRelation.target_memory_id.in_(list(item_ids)),
                )
                relations = list((await session.execute(rel_stmt)).scalars().all())

        raw_profile, _ = await self.profile_service.get_profile(acc, own)
        profile, _ = sanitize_profile(raw_profile)

        q = (query or "").strip().lower()
        cat_filter = (category_filter or "").strip().lower()
        if cat_filter == "all":
            cat_filter = ""

        # Resolve user display name from profile facts or core human block if present
        resolved_user_name = user_name
        human_block = (profile.core_memory_blocks.get("human") or "").strip()
        for text_cand in [human_block] + list(profile.explicit_facts):
            m_name = re.search(r"\b(?:name\s+is|call\s+me)\s+([A-Z][a-zA-Z'-]{1,30})\b", text_cand)
            if m_name:
                resolved_user_name = m_name.group(1)
                break

        nodes: List[Dict[str, Any]] = [
            {
                "id": "root:user",
                "label": resolved_user_name,
                "kind": "root",
                "hub_key": "Root",
                "category": "Person",
                "theme": "orange",
                "icon": "user",
                "content": human_block or f"Primary owner profile for {resolved_user_name}",
                "memory_type": "profile",
                "confidence": 1.0,
                "importance": 1.0,
                "entities": [resolved_user_name],
                "triples": [],
            }
        ]
        edges: List[Dict[str, Any]] = []
        hub_children: Dict[str, List[str]] = {h["key"]: [] for h in HUB_DEFINITIONS}
        all_triples: List[Dict[str, Any]] = []

        for hub in HUB_DEFINITIONS:
            nodes.append({
                "id": hub["id"],
                "label": hub["key"],
                "kind": "hub",
                "hub_key": hub["key"],
                "category": hub["category"],
                "theme": hub["theme"],
                "icon": hub["icon"],
                "content": f"{hub['key']} cluster in Sunday's Cognee knowledge graph.",
                "memory_type": "hub",
                "confidence": 1.0,
                "importance": 0.9,
                "entities": [],
                "triples": [],
            })
            edges.append({
                "id": f"edge:root->{hub['id']}",
                "source": "root:user",
                "target": hub["id"],
                "relation_type": "has_domain",
                "confidence": 1.0,
                "kind": "hub_spoke",
            })

        hub_by_key = {h["key"]: h for h in HUB_DEFINITIONS}
        seen_leaf_labels: Dict[str, Set[str]] = {h["key"]: set() for h in HUB_DEFINITIONS}
        item_node_ids: Set[str] = set()

        def _matches_filters(content: str, label: str, cat: str, hub_key: str, triples_list: List[Dict[str, Any]]) -> bool:
            if cat_filter:
                if cat_filter == "goal":
                    if cat.lower() != "goal" and "goal" not in content.lower():
                        return False
                elif cat_filter != cat.lower() and cat_filter not in hub_key.lower():
                    return False
            if q:
                hay = f"{label} {content} {hub_key} " + " ".join(
                    f"{t.get('subject', '')} {t.get('predicate', '')} {t.get('object', '')}"
                    for t in triples_list
                )
                if q not in hay.lower():
                    return False
            return True

        # Add persistent SQL MemoryItems
        for item in items:
            try:
                meta = json.loads(item.metadata_json or "{}")
                if not isinstance(meta, dict):
                    meta = {}
            except Exception:
                meta = {}

            extracted = (
                {
                    "entities": meta.get("entities") or extract_entities_regex(item.content),
                    "triples": meta.get("triples") or [],
                    "hub_key": meta.get("hub_key"),
                    "filter_category": meta.get("filter_category"),
                }
            )
            if not extracted["hub_key"] or not extracted["triples"] or not extracted["filter_category"]:
                fresh = extract_knowledge_triples(
                    item.content,
                    subject_name=resolved_user_name,
                    memory_type=str(item.memory_type),
                    project_tag=item.project_tag,
                    profile_bucket=meta.get("profile_bucket"),
                )
                if not extracted["entities"]:
                    extracted["entities"] = fresh["entities"]
                if not extracted["triples"]:
                    extracted["triples"] = fresh["triples"]
                if not extracted["hub_key"] or meta.get("profile_bucket"):
                    extracted["hub_key"] = fresh["hub_key"]
                if not extracted["filter_category"] or meta.get("profile_bucket"):
                    extracted["filter_category"] = fresh["filter_category"]

            hub_key = extracted["hub_key"] if extracted["hub_key"] in hub_by_key else "Personal"
            cat = extracted["filter_category"] or hub_by_key[hub_key]["category"]
            label = _short_label(item.content, item.project_tag, extracted["entities"])

            if not _matches_filters(item.content, label, cat, hub_key, extracted["triples"]):
                continue

            node_id = f"mem:{item.id}"
            item_node_ids.add(str(item.id))
            hub_id = hub_by_key[hub_key]["id"]
            seen_leaf_labels[hub_key].add(label.lower())
            hub_children[hub_key].append(node_id)

            for t in extracted["triples"]:
                all_triples.append({**t, "memory_id": str(item.id)})

            nodes.append({
                "id": node_id,
                "memory_id": str(item.id),
                "label": label,
                "kind": "memory",
                "hub_key": hub_key,
                "sub_cluster": classify_sub_cluster(item.content, hub_key),
                "category": cat,
                "theme": "orange" if hub_key == "Preferences" or cat == "Goal" else "cyan",
                "icon": "goal" if cat == "Goal" else ("code" if hub_key == "Projects" else "layers"),
                "content": item.content,
                "memory_type": item.memory_type,
                "project_tag": item.project_tag,
                "confidence": float(item.confidence or 0.8),
                "importance": float(item.importance or 0.5),
                "version": int(item.version or 1),
                "created_at": item.created_at.isoformat() if item.created_at else None,
                "updated_at": item.updated_at.isoformat() if item.updated_at else None,
                "entities": extracted["entities"],
                "triples": extracted["triples"],
            })
            edges.append({
                "id": f"edge:{hub_id}->{node_id}",
                "source": hub_id,
                "target": node_id,
                "relation_type": "contains",
                "confidence": float(item.confidence or 0.85),
                "kind": "branch",
            })

        # Incorporate PersonalProfile buckets so preferences, projects, goals & interests show up even before SQL extraction duplication
        bucket_map = [
            ("active_projects", "Projects", "Project", "project"),
            ("technical_expertise", "Tech & Tools", "Topic", "tech"),
            ("explicit_interests", "Interests", "Topic", "interest"),
            ("communication_preferences", "Preferences", "Goal", "preference"),
            ("preferred_workflows", "Preferences", "Goal", "workflow"),
            ("long_term_goals", "Preferences", "Goal", "goal"),
            ("explicit_facts", "Personal", "Person", "fact"),
        ]
        sql_contents_lower = [str(i.content or "").lower() for i in items]
        for bucket_attr, hub_key, cat, mtype in bucket_map:
            entries = getattr(profile, bucket_attr, None) or []
            for idx, val in enumerate(entries[:8]):
                text_val = str(val).strip()
                if not text_val:
                    continue
                low_val = text_val.lower()
                if any(low_val in sc or sc in low_val for sc in sql_contents_lower):
                    continue
                lbl = _short_label(text_val)
                if lbl.lower() in seen_leaf_labels[hub_key]:
                    continue
                if not _matches_filters(text_val, lbl, cat, hub_key, []):
                    continue
                seen_leaf_labels[hub_key].add(lbl.lower())
                node_id = f"profile:{bucket_attr}:{idx}"
                hub_id = hub_by_key[hub_key]["id"]
                hub_children[hub_key].append(node_id)
                nodes.append({
                    "id": node_id,
                    "label": lbl,
                    "kind": "profile",
                    "hub_key": hub_key,
                    "sub_cluster": classify_sub_cluster(text_val, hub_key),
                    "category": cat,
                    "theme": "orange" if hub_key == "Preferences" else "cyan",
                    "icon": "layers",
                    "content": text_val,
                    "memory_type": mtype,
                    "confidence": 0.9,
                    "importance": 0.75,
                    "entities": extract_entities_regex(text_val),
                    "triples": extract_knowledge_triples(text_val, subject_name=resolved_user_name, memory_type=mtype)["triples"],
                })
                edges.append({
                    "id": f"edge:{hub_id}->{node_id}",
                    "source": hub_id,
                    "target": node_id,
                    "relation_type": "profile_item",
                    "confidence": 0.9,
                    "kind": "branch",
                })

        # Add SQL MemoryRelation edges (cobweb cross-links!)
        for rel in relations:
            if str(rel.source_memory_id) in item_node_ids and str(rel.target_memory_id) in item_node_ids:
                edges.append({
                    "id": f"rel:{rel.id}",
                    "source": f"mem:{rel.source_memory_id}",
                    "target": f"mem:{rel.target_memory_id}",
                    "relation_type": rel.relation_type,
                    "confidence": float(rel.confidence or 0.8),
                    "kind": "relation",
                })

        # Synthesize cobweb cross-links between nodes sharing entities if few SQL relations exist yet
        leaf_nodes = [n for n in nodes if n["kind"] in {"memory", "profile"}]
        entity_owners: Dict[str, List[str]] = {}
        for ln in leaf_nodes:
            for ent in ln.get("entities") or []:
                ek = ent.lower()
                if ek in {"user", "sunday", "assistant"} or len(ek) < 3:
                    continue
                entity_owners.setdefault(ek, []).append(ln["id"])
        existing_pairs = {tuple(sorted((e["source"], e["target"]))) for e in edges}
        for ek, owner_ids in entity_owners.items():
            if len(owner_ids) < 2:
                continue
            anchor = owner_ids[0]
            for other in owner_ids[1:4]:
                pair = tuple(sorted((anchor, other)))
                if pair not in existing_pairs:
                    existing_pairs.add(pair)
                    edges.append({
                        "id": f"ent:{ek}:{anchor}->{other}",
                        "source": anchor,
                        "target": other,
                        "relation_type": f"shared:{ek}",
                        "confidence": 0.76,
                        "kind": "cobweb",
                    })

        return {
            "user_name": resolved_user_name,
            "nodes": nodes,
            "edges": edges,
            "hubs": [
                {**h, "child_count": len(hub_children[h["key"]])}
                for h in HUB_DEFINITIONS
            ],
            "core_memory_blocks": dict(profile.core_memory_blocks),
            "triples": all_triples[:80],
            "stats": {
                "total_memories": len(leaf_nodes),
                "total_connections": len(edges),
                "sql_memories": len(items),
                "sql_relations": len(relations),
                "last_sync": datetime.now(timezone.utc).isoformat(),
            },
        }
