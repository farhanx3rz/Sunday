"""Structured context block primitives adapting Letta and Hermes Agent patterns.

Provides typed, prioritized memory and prompt blocks (SystemPolicyBlock,
TaskWorkingMemoryBlock, UserPreferencesBlock, RecalledContextBlock, SkillCatalogBlock)
and a ContextWindowManager that enforces token budgets, never drops system policies,
and pages older step observations.
"""

from enum import Enum
import math
from typing import Any, Dict, List, Optional, Sequence, Union
from pydantic import BaseModel, Field


class BlockType(str, Enum):
    SYSTEM_POLICY = "system_policy"
    TASK_WORKING_MEMORY = "task_working_memory"
    USER_PREFERENCES = "user_preferences"
    RECALLED_CONTEXT = "recalled_context"
    SKILL_CATALOG = "skill_catalog"
    CUSTOM = "custom"


def sanitize_observation_payload(val: Any, *, max_str_chars: int = 2000) -> Any:
    """Recursively redact raw base64 images and truncate oversized strings in observation payloads."""
    if isinstance(val, str):
        if len(val) > max_str_chars:
            return val[:max_str_chars] + f"... [+{len(val) - max_str_chars} chars]"
        return val
    if isinstance(val, dict):
        cleaned: Dict[str, Any] = {}
        for k, v in val.items():
            key_str = str(k)
            if key_str in {"base64_png", "cropped_image_b64", "image_b64", "screenshot_b64"} and isinstance(v, str) and v:
                cleaned[key_str] = f"<redacted_base64 len={len(v)}>"
            else:
                cleaned[key_str] = sanitize_observation_payload(v, max_str_chars=max_str_chars)
        return cleaned
    if isinstance(val, list):
        if len(val) > 50:
            return [sanitize_observation_payload(x, max_str_chars=max_str_chars) for x in val[:50]] + [
                f"... (+{len(val) - 50} items)"
            ]
        return [sanitize_observation_payload(x, max_str_chars=max_str_chars) for x in val]
    return val


class ContextBlock(BaseModel):
    """Base class for structured context blocks."""

    title: str = Field(..., description="Block title/heading")
    content: str = Field(default="", description="Block text body")
    priority: int = Field(default=50, ge=0, le=100, description="Priority from 0 (lowest) to 100 (inviolable)")
    block_type: BlockType = Field(default=BlockType.CUSTOM, description="Block semantic classification")
    max_tokens: Optional[int] = Field(default=None, description="Optional per-block token cap")
    is_truncated: bool = Field(default=False, description="Whether block was truncated during compilation")
    metadata: Dict[str, Any] = Field(default_factory=dict, description="Arbitrary block metadata")

    def render(self) -> str:
        """Render block to markdown string."""
        stripped = self.content.strip()
        if not stripped:
            return ""
        return f"### {self.title}\n{stripped}\n"

    def estimated_tokens(self) -> int:
        """Estimate token count (approx. 4 characters per token)."""
        stripped = self.content.strip()
        if not stripped:
            return 0
        return max(1, math.ceil(len(stripped) / 4.0))

    def truncate_to_tokens(self, max_tokens: int) -> "ContextBlock":
        """Return a copy of the block truncated to fit within max_tokens."""
        if max_tokens <= 0:
            return self.model_copy(update={"content": "", "is_truncated": True})

        current_tokens = self.estimated_tokens()
        if current_tokens <= max_tokens:
            return self.model_copy()

        # Allocate characters for truncation indicator "... [truncated]" (~17 chars = ~4 tokens)
        suffix = "\n... [truncated]"
        suffix_tokens = math.ceil(len(suffix) / 4.0)
        target_tokens = max(1, max_tokens - suffix_tokens)
        max_chars = target_tokens * 4

        truncated_content = self.content[:max_chars].rstrip() + suffix
        return self.model_copy(update={
            "content": truncated_content,
            "is_truncated": True,
        })


class SystemPolicyBlock(ContextBlock):
    """Safety rules, execution invariants, and offline lock policy. Inviolable priority 100."""
    block_type: BlockType = BlockType.SYSTEM_POLICY
    priority: int = 100


class TaskWorkingMemoryBlock(ContextBlock):
    """Current task goal, constraints, plan steps, and active working state. Priority 90."""
    block_type: BlockType = BlockType.TASK_WORKING_MEMORY
    priority: int = 90


class UserPreferencesBlock(ContextBlock):
    """User preferences, personalization constraints, and interaction settings. Priority 80."""
    block_type: BlockType = BlockType.USER_PREFERENCES
    priority: int = 80


class RecalledContextBlock(ContextBlock):
    """Scoped episodic and semantic memories retrieved from durable store. Priority 70."""
    block_type: BlockType = BlockType.RECALLED_CONTEXT
    priority: int = 70


class SkillCatalogBlock(ContextBlock):
    """Progressive skill disclosure and compact tool definitions. Priority 60."""
    block_type: BlockType = BlockType.SKILL_CATALOG
    priority: int = 60


class ContextWindowManager:
    """Manages context assembly, priority-based budget enforcement, and observation paging."""

    def __init__(
        self,
        max_tokens: int = 4096,
        total_budget: Optional[int] = None,
    ) -> None:
        self.total_budget = total_budget if total_budget is not None else max_tokens
        self._blocks: Dict[str, ContextBlock] = {}

    @property
    def max_tokens(self) -> int:
        return self.total_budget

    def add_block(self, block: ContextBlock) -> None:
        """Add or replace a context block by its title, protecting inviolable blocks."""
        existing = self._blocks.get(block.title)
        if existing is not None and existing.priority >= 100 and block.priority < 100:
            raise ValueError(
                f"Cannot overwrite inviolable system policy block '{block.title}' with lower-priority block (priority {block.priority})"
            )
        self._blocks[block.title] = block

    def get_block(self, title: str) -> Optional[ContextBlock]:
        """Retrieve a block by title."""
        return self._blocks.get(title)

    def remove_block(self, title: str) -> Optional[ContextBlock]:
        """Remove and return a block by title."""
        return self._blocks.pop(title, None)

    def clear(self) -> None:
        """Clear all blocks."""
        self._blocks.clear()

    def compile(self) -> str:
        """Compile blocks into a unified context string respecting total token budget.

        Invariants:
        1. SystemPolicyBlock (priority 100) is NEVER evicted or dropped.
        2. Higher priority blocks are allocated budget first.
        3. If budget is constrained, lower priority blocks are truncated or omitted.
        """
        if not self._blocks:
            return ""

        # Filter out empty blocks
        active_blocks = [b for b in self._blocks.values() if b.content.strip()]
        if not active_blocks:
            return ""

        # Sort blocks descending by priority; tie-break by title
        sorted_blocks = sorted(active_blocks, key=lambda b: (-b.priority, b.title))

        # Always protect priority 100 blocks
        policy_blocks = [b for b in sorted_blocks if b.priority >= 100]
        other_blocks = [b for b in sorted_blocks if b.priority < 100]

        policy_tokens = sum(b.estimated_tokens() for b in policy_blocks)
        remaining_budget = max(0, self.total_budget - policy_tokens)

        compiled_blocks: List[ContextBlock] = list(policy_blocks)

        for block in other_blocks:
            # Check if block has its own local max_tokens
            block_budget = block.max_tokens if block.max_tokens is not None else remaining_budget
            effective_cap = min(remaining_budget, block_budget)

            block_tokens = block.estimated_tokens()

            if effective_cap <= 0:
                # No budget left for this lower-priority block
                continue

            if block_tokens <= effective_cap:
                compiled_blocks.append(block)
                remaining_budget -= block_tokens
            elif effective_cap >= 15:
                # Partially fit truncated block and deduct only the tokens consumed
                truncated = block.truncate_to_tokens(effective_cap)
                compiled_blocks.append(truncated)
                remaining_budget = max(0, remaining_budget - truncated.estimated_tokens())
            else:
                # Insufficient budget even for truncated snippet
                continue

        # Sort compiled blocks in standard display order: priority descending, title ascending
        compiled_blocks.sort(key=lambda b: (-b.priority, b.title))

        rendered_sections = [b.render() for b in compiled_blocks if b.render()]
        return "\n".join(rendered_sections).strip()

    def page_observations(
        self,
        observations: Sequence[Union[Dict[str, Any], Any]],
        max_recent: int = 3,
    ) -> str:
        """Page execution step observations: summarize older steps, display full details for recent.

        Adapts the Letta / Hermes observation paging pattern.

        Args:
            observations: List of observation dictionaries or StepObservation instances.
            max_recent: Number of most recent steps to display with full details.

        Returns:
            Formatted observation text.
        """
        if not observations:
            return ""

        # Normalize observation items to dictionary
        normalized: List[Dict[str, Any]] = []
        for obs in observations:
            if hasattr(obs, "to_paging_dict") and callable(obs.to_paging_dict):
                normalized.append(obs.to_paging_dict())
            elif isinstance(obs, dict):
                normalized.append(obs)
            else:
                normalized.append({
                    "step_id": getattr(obs, "step_id", "?"),
                    "action": getattr(obs, "action", getattr(obs, "tool", "unknown_action")),
                    "status": getattr(obs, "status", "unknown"),
                    "result": getattr(obs, "output", getattr(obs, "result", getattr(obs, "error", ""))),
                    "duration": getattr(obs, "duration_seconds", getattr(obs, "duration", 0.0)),
                })

        n = len(normalized)
        if n <= max_recent:
            older = []
            recent = list(normalized)
        else:
            older = list(normalized[: n - max_recent])
            recent = list(normalized[n - max_recent :])

        lines: List[str] = []

        if older:
            lines.append("#### Prior Steps (Summarized)")
            for obs in older:
                step_id = obs.get("step_id", "?")
                action = obs.get("action", "unknown_action")
                status = obs.get("status", "unknown")
                summary = sanitize_observation_payload(
                    obs.get("summary") or obs.get("result") or obs.get("output") or "",
                    max_str_chars=120,
                )
                # Compact summary to single line
                compact = str(summary).replace("\n", " ").strip()
                if len(compact) > 80:
                    compact = compact[:77] + "..."
                lines.append(f"- Step {step_id} [{action}]: {status} ({compact})")
            lines.append("")

        if recent:
            lines.append("#### Recent Step Details")
            for obs in recent:
                step_id = obs.get("step_id", "?")
                action = obs.get("action", "unknown_action")
                status = obs.get("status", "unknown")
                raw_details = obs.get("result") or obs.get("output") or obs.get("details") or ""
                details = sanitize_observation_payload(raw_details, max_str_chars=1200)
                lines.append(f"- Step {step_id} [{action}]: status={status}")
                if details:
                    lines.append(f"  Result: {str(details).strip()}")

        return "\n".join(lines).strip()

    def update_task_memory(
        self,
        intent: Any,
        steps: Optional[Sequence[Any]] = None,
        active_step_id: Optional[str] = None,
    ) -> None:
        """Update TaskWorkingMemoryBlock from Intent and current plan steps."""
        lines = [
            f"Goal: {getattr(intent, 'goal', str(intent))}",
            f"Category: {getattr(intent, 'task_category', getattr(intent, 'category', 'general'))}",
        ]
        constraints = getattr(intent, "constraints", [])
        if constraints:
            lines.append("Constraints: " + "; ".join(str(c) for c in constraints))
        criteria = getattr(intent, "success_criteria", [])
        if criteria:
            lines.append("Success Criteria: " + "; ".join(str(c) for c in criteria))

        if steps:
            lines.append("\nPlan Steps:")
            for s in steps:
                s_id = getattr(s, "step_id", "?")
                desc = getattr(s, "description", "")
                st = getattr(s, "status", "pending")
                status_str = st.value if hasattr(st, "value") else str(st)
                marker = " [ACTIVE]" if str(s_id) == str(active_step_id) else ""
                lines.append(f"- Step {s_id}: {desc} ({status_str}){marker}")

        block = TaskWorkingMemoryBlock(
            title="Task Working Memory",
            content="\n".join(lines),
        )
        self.add_block(block)

    def update_observations(
        self,
        observations: Sequence[Union[Dict[str, Any], Any]],
        max_recent: int = 3,
    ) -> None:
        """Persist paged step observations into bounded Step Observations context block."""
        paged = self.page_observations(observations, max_recent=max_recent)
        if not paged.strip():
            self.remove_block("Step Observations")
            return
        self.add_block(
            ContextBlock(
                title="Step Observations",
                content=paged,
                priority=85,
                block_type=BlockType.CUSTOM,
            )
        )

    def update_recalled_context(self, memories: Sequence[Any]) -> None:
        """Update RecalledContextBlock from retrieved memory items."""
        if not memories:
            self.remove_block("Recalled Context")
            return

        lines: List[str] = []
        for mem in memories:
            if isinstance(mem, str):
                lines.append(f"- {mem}")
            elif isinstance(mem, dict):
                content = mem.get("content") or mem.get("text") or str(mem)
                lines.append(f"- {content}")
            else:
                content = getattr(mem, "content", getattr(mem, "text", str(mem)))
                lines.append(f"- {content}")

        block = RecalledContextBlock(
            title="Recalled Context",
            content="\n".join(lines),
        )
        self.add_block(block)

    def update_skill_catalog(self, skills: Sequence[Dict[str, Any]]) -> None:
        """Update SkillCatalogBlock from tool and skill definitions."""
        if not skills:
            self.remove_block("Skill Catalog")
            return

        lines: List[str] = []
        for skill in skills:
            name = skill.get("name") or skill.get("tool_id") or "unknown_tool"
            desc = skill.get("description", "")
            lines.append(f"- `{name}`: {desc}")

        block = SkillCatalogBlock(
            title="Skill Catalog",
            content="\n".join(lines),
        )
        self.add_block(block)

    def update_user_preferences(self, summary: str) -> None:
        """Update UserPreferencesBlock from personal profile & learned preferences."""
        clean = (summary or "").strip()
        if not clean:
            self.remove_block("User Preferences")
            return
        self.add_block(UserPreferencesBlock(title="User Preferences", content=clean))

    def update_emotional_guidance(self, guidance: str) -> None:
        """Update bounded emotional adaptation block (priority 75)."""
        clean = (guidance or "").strip()
        if not clean:
            self.remove_block("Emotional Context")
            return
        self.add_block(
            ContextBlock(
                title="Emotional Context",
                content=clean,
                priority=75,
                block_type=BlockType.CUSTOM,
            )
        )

    def update_self_awareness(self, summary: str) -> None:
        """Update bounded Self-Model / capability awareness block (priority 65)."""
        clean = (summary or "").strip()
        if not clean:
            self.remove_block("Self-Awareness & Capabilities")
            return
        self.add_block(
            ContextBlock(
                title="Self-Awareness & Capabilities",
                content=clean,
                priority=65,
                block_type=BlockType.CUSTOM,
            )
        )


# Aliases for backward compatibility
ContextCompiler = ContextWindowManager
ContextManager = ContextWindowManager
