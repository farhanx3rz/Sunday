"""Dynamic Personal Context Profile service with strict tenant isolation.

Stores and updates:
- Explicitly stated facts
- Repeatedly observed preferences
- Inferred characteristics (kept distinct from explicit facts)
- Temporary contextual state (with expiration)
- Privacy & personalization controls (emotional inference, proactivity, retention)
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import re
from typing import Any, Dict, List, Optional, Union
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from sunday.memory.models import PersonalProfileRecord

logger = logging.getLogger("sunday.memory.personal_profile")


class PersonalizationSettings(BaseModel):
    emotional_inference_enabled: bool = True
    proactive_enabled: bool = True
    retention_days: int = Field(default=90, ge=1, le=3650)
    disabled_categories: List[str] = Field(default_factory=list)


DEFAULT_CORE_MEMORY_BLOCKS: Dict[str, str] = {
    "persona": "You are Sunday, an intelligent, calm, honest, and technically capable personal AI companion.",
    "human": "",
    "active_goals": "",
    "scratchpad": "",
}

_ARCH_TRIPLE_RE = re.compile(
    r"\*\*(?:uses|contains|coordinates|controls|requests inference through|proposes actions to|"
    r"authorizes|dispatches|communicates with|is planned to communicate with|enforces|connects|"
    r"version\s+\d)\b|^\s*\*\*\s+(?:established|consolidated|added|reconciled|completed)\b",
    re.IGNORECASE,
)

_ARCH_COMPONENT_PREFIX_RE = re.compile(
    r"^(?:[-*]\s*)?(?:"
    r"ModelGateway|ProviderRegistry|ModelCatalog|ModelRouter|TaskClassifier|RuntimeRoutingStateStore|"
    r"Tool Registry|Capability Registry|Tool Executor|Permission Broker|PC Device Worker|Device Protocol|"
    r"Local Execution Capabilities|DurableEncryptedResultCache|PostgreSQL|pgvector|Alembic|"
    r"Encrypted Artifact Storage|Event Stream|Cloud API|Sunday Core|Client Authority|System Overview|"
    r"Memory Infrastructure|Working Memory|Archival Memory|Knowledge Graph|Memory Service|"
    r"Restricted Autonomy|Full Autonomy|Operating Modes|OFFLINE LOCK|Security Components|"
    r"Desktop Application|Mobile PWA|Orchestrator|Cognitive Core"
    r")\s*:",
    re.IGNORECASE,
)

_ARCH_BOILERPLATE_PHRASES = (
    "maintains registered model provider integrations",
    "maintains information about available models and their capabilities",
    "selects eligible models according to task requirements",
    "classifies requests to help determine appropriate model",
    "persists runtime model-routing state across application restarts",
    "contains code-defined tool contracts",
    "maintains the system's available capability definitions",
    "coordinates the execution of authorized tools",
    "central authorization authority. evaluates proposed actions",
    "a separate windows process paired with sunday core",
    "defines versioned task invocation and result contracts",
    "filesystem operations. browser and browser-profile interaction",
    "provides encrypted, bounded result caching",
    "canonical database for persistent system records",
    "vector extension supporting semantic memory retrieval",
    "database schema migration management",
    "supports explicitly synchronized artifacts where required",
    "publishes task and system updates to connected clients",
    "built using tauri 2 and react 18",
    "planned client application. intended to share",
    "clients submit requests and display system state",
    "dedicated research and citation package.",
    "reusable skills subsystem.",
    "background scheduler and automation subsystem.",
    "mobile pwa application.",
    "public cloud rollout and installer distribution work.",
    "elevated windows firewall rule cycling.",
    "future components must integrate with existing registries",
    "default operating configuration. requires approval",
    "supports unattended multi-step execution within configured policy boundaries",
    "enforces network-egress restrictions. prevents unauthorized cloud communication",
    "multi-tenant authentication and isolation. centralizednetworkpolicy",
    "the single model-inference and provider-routing entry point",
    "contains four principal memory blocks",
    "stores information intended to remain available beyond the active working context",
    "postgresql provides canonical persistence",
    "provides canonical persistent memory. supports memory extraction",
    "represents entities, concepts, events, projects, and memories as connected nodes",
    "computer automation, tool calling, and model orchestration.",
    "`online`. `offline lock`.",
)


def is_architecture_noise(text: str) -> bool:
    """Identify low-level system architecture specs and KG triples that should not crowd user profile prompts."""
    clean = (text or "").strip()
    if not clean:
        return False
    if _ARCH_TRIPLE_RE.search(clean):
        return True
    if _ARCH_COMPONENT_PREFIX_RE.match(clean):
        return True
    low = clean.lstrip("-* ").lower()
    return any(phrase in low for phrase in _ARCH_BOILERPLATE_PHRASES)


def _trim_block_to_budget(
    text: str,
    max_chars: int = 2500,
    *,
    preserve_first_line: bool = False,
) -> str:
    """Trim a multi-line working-memory block cleanly at line boundaries without mid-word slicing."""
    clean = (text or "").strip()
    if len(clean) <= max_chars:
        return clean
    lines = [ln for ln in clean.splitlines() if ln.strip()]
    if not lines:
        return ""
    if preserve_first_line and len(lines) > 1:
        head = lines[0]
        tail = lines[1:]
        while tail and len("\n".join([head, *tail])) > max_chars:
            tail.pop(0)
        lines = [head, *tail]
    else:
        while len(lines) > 1 and len("\n".join(lines)) > max_chars:
            lines.pop(0)
    joined = "\n".join(lines)
    if len(joined) > max_chars:
        clipped = joined[:max_chars]
        if " " in clipped:
            clipped = clipped.rsplit(" ", 1)[0]
        return clipped.rstrip(" ,;:-")
    return joined


def _is_truncated_leading_fragment(line: str) -> bool:
    """Detect mid-word chopped first lines caused by legacy character slicing (e.g. 'lection, model...')."""
    s = (line or "").strip()
    if not s:
        return False
    if s.startswith(("-", "*", "`", "[")):
        return False
    return bool(re.match(r"^[a-z]{2,}\b", s))


def sanitize_profile(profile: "PersonalProfile") -> tuple["PersonalProfile", bool]:
    """Return a cleaned copy of PersonalProfile with architecture spam and mid-word fragments removed."""
    cleaned = profile.model_copy(deep=True)
    changed = False

    for field_name in ("active_projects", "technical_expertise"):
        orig_list = list(getattr(cleaned, field_name) or [])
        filtered = [item for item in orig_list if item.strip() and not is_architecture_noise(item)]
        if filtered != orig_list:
            setattr(cleaned, field_name, filtered)
            changed = True

    blocks = dict(cleaned.core_memory_blocks or {})
    for k, default_v in DEFAULT_CORE_MEMORY_BLOCKS.items():
        blocks.setdefault(k, default_v)

    for block_key in ("human", "active_goals", "scratchpad", "persona"):
        raw_val = str(blocks.get(block_key, "") or "").strip()
        if not raw_val:
            continue
        lines = [ln.strip() for ln in raw_val.splitlines() if ln.strip()]
        if lines and block_key != "persona" and _is_truncated_leading_fragment(lines[0]):
            lines.pop(0)
            changed = True

        kept_lines: List[str] = []
        for idx, ln in enumerate(lines):
            if is_architecture_noise(ln):
                changed = True
                continue
            kept_lines.append(ln)

        if block_key == "persona":
            base_persona = DEFAULT_CORE_MEMORY_BLOCKS["persona"]
            if not kept_lines or kept_lines[0] != base_persona:
                kept_lines = [base_persona, *[ln for ln in kept_lines if ln != base_persona]]
                if "\n".join(kept_lines) != raw_val:
                    changed = True

        new_val = _trim_block_to_budget(
            "\n".join(kept_lines),
            max_chars=2500,
            preserve_first_line=(block_key == "persona"),
        )
        if new_val != raw_val:
            blocks[block_key] = new_val
            changed = True

    if not blocks.get("human") and cleaned.explicit_facts:
        blocks["human"] = _trim_block_to_budget(
            "\n".join(f"- {f}" for f in cleaned.explicit_facts[:6] if f.strip()),
            max_chars=2500,
        )
        changed = True

    cleaned.core_memory_blocks = blocks
    return cleaned, changed


class PersonalProfile(BaseModel):
    """Structured personal context profile scoped to a single (account_id, owner_id)."""

    communication_preferences: List[str] = Field(default_factory=list)
    long_term_goals: List[str] = Field(default_factory=list)
    active_projects: List[str] = Field(default_factory=list)
    frequent_topics: List[str] = Field(default_factory=list)
    preferred_workflows: List[str] = Field(default_factory=list)
    technical_expertise: List[str] = Field(default_factory=list)
    recurring_frustrations: List[str] = Field(default_factory=list)
    decision_preferences: List[str] = Field(default_factory=list)
    ongoing_commitments: List[str] = Field(default_factory=list)
    explicit_interests: List[str] = Field(default_factory=list)

    explicit_facts: List[str] = Field(default_factory=list)
    observed_preferences: List[str] = Field(default_factory=list)
    inferred_characteristics: List[str] = Field(default_factory=list)
    temporary_context: List[Dict[str, Any]] = Field(default_factory=list)

    # Hermes / MemGPT real-time self-editable working memory blocks
    core_memory_blocks: Dict[str, str] = Field(default_factory=lambda: dict(DEFAULT_CORE_MEMORY_BLOCKS))

    settings: PersonalizationSettings = Field(default_factory=PersonalizationSettings)


class PersonalProfileService:
    """Manages persistent PersonalProfileRecord rows per (account_id, owner_id)."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self.session_factory = session_factory

    @staticmethod
    def _scope(account_id: Union[UUID, str], owner_id: Union[UUID, str]) -> tuple[str, str]:
        return str(account_id), str(owner_id)

    @staticmethod
    def _prune_temporary_context(profile: PersonalProfile) -> None:
        now = datetime.now(timezone.utc)
        kept: List[Dict[str, Any]] = []
        for entry in profile.temporary_context:
            exp_raw = entry.get("expires_at")
            if not exp_raw:
                kept.append(entry)
                continue
            try:
                exp = datetime.fromisoformat(str(exp_raw).replace("Z", "+00:00"))
                if exp.tzinfo is None:
                    exp = exp.replace(tzinfo=timezone.utc)
                if exp > now:
                    kept.append(entry)
            except ValueError:
                continue
        profile.temporary_context = kept[-20:]

    async def get_profile(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
    ) -> tuple[PersonalProfile, Dict[str, Any]]:
        acc, own = self._scope(account_id, owner_id)
        async with self.session_factory() as session:
            stmt = select(PersonalProfileRecord).where(
                PersonalProfileRecord.account_id == acc,
                PersonalProfileRecord.owner_id == own,
            )
            res = await session.execute(stmt)
            row = res.scalar_one_or_none()
            if row is None:
                return PersonalProfile(), {}
            try:
                profile = PersonalProfile.model_validate_json(row.profile_json or "{}")
            except Exception:
                profile = PersonalProfile()
            self._prune_temporary_context(profile)
            try:
                emotional = json.loads(row.emotional_state_json or "{}")
                if not isinstance(emotional, dict):
                    emotional = {}
            except Exception:
                emotional = {}
            return profile, emotional

    async def save_profile(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        profile: PersonalProfile,
        emotional_state: Optional[Dict[str, Any]] = None,
    ) -> PersonalProfile:
        acc, own = self._scope(account_id, owner_id)
        self._prune_temporary_context(profile)
        async with self.session_factory() as session:
            stmt = select(PersonalProfileRecord).where(
                PersonalProfileRecord.account_id == acc,
                PersonalProfileRecord.owner_id == own,
            )
            res = await session.execute(stmt)
            row = res.scalar_one_or_none()
            if row is None:
                row = PersonalProfileRecord(
                    account_id=acc,
                    owner_id=own,
                    profile_json=profile.model_dump_json(),
                    emotional_state_json=json.dumps(emotional_state or {}),
                    version=1,
                )
                session.add(row)
            else:
                row.profile_json = profile.model_dump_json()
                if emotional_state is not None:
                    row.emotional_state_json = json.dumps(emotional_state)
                row.version = (row.version or 1) + 1
            await session.commit()
            return profile

    async def update_settings(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        updates: Dict[str, Any],
    ) -> PersonalProfile:
        profile, _ = await self.get_profile(account_id, owner_id)
        data = profile.settings.model_dump()
        for key in ("emotional_inference_enabled", "proactive_enabled", "retention_days", "disabled_categories"):
            if key in updates and updates[key] is not None:
                data[key] = updates[key]
        profile.settings = PersonalizationSettings.model_validate(data)
        return await self.save_profile(account_id, owner_id, profile)

    async def clear_emotional_state(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
    ) -> None:
        profile, _ = await self.get_profile(account_id, owner_id)
        await self.save_profile(account_id, owner_id, profile, emotional_state={})

    @staticmethod
    def apply_observation_in_memory(
        profile: PersonalProfile,
        *,
        bucket: str,
        value: str,
        ttl_hours: Optional[float] = None,
    ) -> bool:
        """Mutate a PersonalProfile observation bucket in memory; return True if modified."""
        clean = value.strip()
        if not clean:
            return False
        if bucket == "temporary_context":
            exp = (datetime.now(timezone.utc) + timedelta(hours=ttl_hours or 12.0)).isoformat()
            existing = [t for t in profile.temporary_context if t.get("text") != clean]
            existing.append({"text": clean, "expires_at": exp})
            profile.temporary_context = existing[-20:]
            return True
        if hasattr(profile, bucket):
            lst = getattr(profile, bucket)
            if isinstance(lst, list) and clean not in lst:
                lst.append(clean)
                if len(lst) > 25:
                    setattr(profile, bucket, lst[-25:])
                return True
        return False

    @staticmethod
    def apply_core_block_in_memory(
        profile: PersonalProfile,
        *,
        block: str,
        action: str = "append",
        content: str = "",
        old_content: Optional[str] = None,
    ) -> tuple[str, bool]:
        """Mutate a Hermes/MemGPT core memory block in memory; return (updated_text, replaced)."""
        from sunday.memory.privacy import sanitize_memory_text

        block_key = (block or "human").strip().lower()
        if block_key not in DEFAULT_CORE_MEMORY_BLOCKS:
            block_key = "scratchpad"

        for k, default_v in DEFAULT_CORE_MEMORY_BLOCKS.items():
            profile.core_memory_blocks.setdefault(k, default_v)

        current = str(profile.core_memory_blocks.get(block_key, "") or "")
        clean_new = sanitize_memory_text(content or "").strip()
        replaced = False
        act = (action or "append").strip().lower()

        if act == "replace" and old_content:
            old_clean = old_content.strip()
            if old_clean and old_clean in current:
                updated = current.replace(old_clean, clean_new, 1).strip()
                replaced = True
            elif old_clean and old_clean.lower() in current.lower():
                idx = current.lower().find(old_clean.lower())
                updated = (current[:idx] + clean_new + current[idx + len(old_clean) :]).strip()
                replaced = True
            else:
                updated = f"{current}\n- {clean_new}".strip() if current and clean_new else (current or clean_new)
                replaced = False
        elif act == "overwrite":
            updated = clean_new
            replaced = True
        else:
            if not clean_new:
                updated = current
            elif clean_new.lower() in current.lower():
                updated = current
            else:
                line = f"- {clean_new}" if block_key != "persona" else clean_new
                updated = f"{current}\n{line}".strip() if current else line
                replaced = True

        updated = _trim_block_to_budget(
            updated,
            max_chars=2500,
            preserve_first_line=(block_key == "persona"),
        )
        profile.core_memory_blocks[block_key] = updated
        return updated, replaced

    async def add_observation(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        *,
        bucket: str,
        value: str,
        ttl_hours: Optional[float] = None,
    ) -> PersonalProfile:
        profile, _ = await self.get_profile(account_id, owner_id)
        if not self.apply_observation_in_memory(profile, bucket=bucket, value=value, ttl_hours=ttl_hours):
            return profile
        return await self.save_profile(account_id, owner_id, profile)

    async def update_core_block(
        self,
        account_id: Union[UUID, str],
        owner_id: Union[UUID, str],
        *,
        block: str,
        action: str = "append",
        content: str = "",
        old_content: Optional[str] = None,
    ) -> tuple[PersonalProfile, str, bool]:
        """Hermes/MemGPT real-time mutation of structured working memory blocks."""
        profile, _ = await self.get_profile(account_id, owner_id)
        updated, replaced = self.apply_core_block_in_memory(
            profile,
            block=block,
            action=action,
            content=content,
            old_content=old_content,
        )
        await self.save_profile(account_id, owner_id, profile)
        return profile, updated, replaced

    @staticmethod
    def format_core_blocks_for_prompt(
        profile: PersonalProfile,
        intent: str = "general",
        *,
        already_sanitized: bool = False,
    ) -> str:
        clean_profile = profile if already_sanitized else sanitize_profile(profile)[0]
        blocks = getattr(clean_profile, "core_memory_blocks", {}) or {}
        if intent == "chitchat":
            return ""
        if intent == "assistant_identity":
            persona_val = str(blocks.get("persona", "") or "").strip()
            first_line = persona_val.splitlines()[0].strip() if persona_val else ""
            return f"<persona>\n{first_line[:400]}\n</persona>" if first_line else ""

        if intent == "user_profile":
            keys = ("human", "scratchpad")
        elif intent == "project_architecture":
            keys = ("persona", "active_goals", "scratchpad")
        else:
            keys = ("human", "active_goals", "scratchpad")

        lines: List[str] = []
        for key in keys:
            val = str(blocks.get(key, "") or "").strip()
            if val:
                cap = 500 if intent in {"specific_recall", "general"} else 800
                lines.append(f"<{key}>\n{_trim_block_to_budget(val, max_chars=cap)}\n</{key}>")
        return "\n".join(lines)

    @staticmethod
    def format_for_prompt(
        profile: PersonalProfile,
        intent: str = "general",
        *,
        already_sanitized: bool = False,
    ) -> str:
        clean_profile = profile if already_sanitized else sanitize_profile(profile)[0]
        if intent == "assistant_identity":
            return ""
        if intent == "chitchat":
            identity_facts = [
                f for f in clean_profile.explicit_facts
                if any(k in f.lower() for k in ("name", "i am ", "call me ", "identity"))
            ]
            if identity_facts:
                return "User identity: " + "; ".join(identity_facts[:2])
            return ""

        clean_projects = [p for p in clean_profile.active_projects if not is_architecture_noise(p)]
        clean_tech = [t for t in clean_profile.technical_expertise if not is_architecture_noise(t)]

        lines: List[str] = []
        if intent == "user_profile":
            if clean_profile.explicit_facts:
                lines.append("Explicit user facts: " + "; ".join(clean_profile.explicit_facts[:8]))
            if clean_profile.communication_preferences:
                lines.append("Communication & design preferences: " + "; ".join(clean_profile.communication_preferences[:6]))
            if clean_profile.preferred_workflows:
                lines.append("Preferred workflows: " + "; ".join(clean_profile.preferred_workflows[:6]))
            if clean_profile.explicit_interests:
                lines.append("Interests: " + "; ".join(clean_profile.explicit_interests[:6]))
            if clean_tech:
                lines.append("Technical expertise: " + "; ".join(clean_tech[:5]))
            if clean_projects:
                lines.append("Active projects: " + "; ".join(clean_projects[:5]))
            if clean_profile.long_term_goals:
                lines.append("Long-term goals: " + "; ".join(clean_profile.long_term_goals[:5]))
            if clean_profile.ongoing_commitments:
                lines.append("Ongoing commitments: " + "; ".join(clean_profile.ongoing_commitments[:4]))
            if clean_profile.temporary_context:
                active_temp = [str(t.get("text", "")).strip() for t in clean_profile.temporary_context[-3:] if t.get("text")]
                if active_temp:
                    lines.append("Temporary context (expires): " + "; ".join(active_temp))
            return "\n".join(lines)

        if intent == "project_architecture":
            if clean_profile.communication_preferences:
                lines.append("Communication preferences: " + "; ".join(clean_profile.communication_preferences[:4]))
            if clean_projects:
                lines.append("Active projects: " + "; ".join(clean_projects[:4]))
            return "\n".join(lines)

        # specific_recall / general: concise non-bloated profile summary
        if clean_profile.explicit_facts:
            lines.append("Explicit user facts: " + "; ".join(clean_profile.explicit_facts[:4]))
        if clean_profile.communication_preferences:
            lines.append("Communication preferences: " + "; ".join(clean_profile.communication_preferences[:4]))
        if clean_profile.preferred_workflows:
            lines.append("Preferred workflows: " + "; ".join(clean_profile.preferred_workflows[:4]))
        if clean_projects:
            lines.append("Active projects: " + "; ".join(clean_projects[:3]))
        if clean_profile.long_term_goals:
            lines.append("Long-term goals: " + "; ".join(clean_profile.long_term_goals[:3]))
        if clean_profile.ongoing_commitments:
            lines.append("Ongoing commitments: " + "; ".join(clean_profile.ongoing_commitments[:3]))
        if clean_profile.temporary_context:
            active_temp = [str(t.get("text", "")).strip() for t in clean_profile.temporary_context[-2:] if t.get("text")]
            if active_temp:
                lines.append("Temporary context (expires): " + "; ".join(active_temp))
        return "\n".join(lines)
