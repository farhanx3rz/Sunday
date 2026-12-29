"""Model-budgeted conversation history compaction and older-turn summarization."""
from __future__ import annotations

import hashlib
import logging
import re
from typing import Any, Dict, List, Optional, Sequence

logger = logging.getLogger("sunday.api.conversation_history")

_SUMMARY_CACHE: Dict[tuple[str, str], str] = {}
_SUMMARY_CACHE_MAX = 256

_STALE_VISION_REFUSAL_PHRASES = (
    "cannot analyze images directly",
    "can't answer questions directly",
    "copy and paste the text from",
    "don't have access to your local files or a clipboard",
    "i've copied the text from the image for you",
)

_MODEL_CONTEXT_DEFAULTS = (
    ("gemini", 1_000_000),
    ("claude", 200_000),
    ("deepseek", 128_000),
    ("grok", 131_072),
    ("gpt-4", 128_000),
    ("gpt-5", 200_000),
    ("o1", 128_000),
    ("o3", 200_000),
    ("qwen", 32_768),
    ("bonsai", 32_768),
    ("llama", 32_768),
    ("devstral", 32_768),
)


def _is_stale_vision_refusal(content: str) -> bool:
    low = content.lower()
    return any(phrase in low for phrase in _STALE_VISION_REFUSAL_PHRASES)


def resolve_model_context_window(
    model_name: Optional[str],
    *,
    gateway: Optional[Any] = None,
    is_local: bool = False,
) -> int:
    """Resolve the model's context window in tokens from catalog or family defaults."""
    target = (model_name or "").strip().lower()
    if gateway is not None and hasattr(gateway, "catalog") and target:
        try:
            for entry in gateway.catalog.list():
                ename = str(getattr(entry, "name", "") or "").lower()
                eid = str(getattr(entry, "id", "") or "").lower()
                if target in {ename, eid} or (ename and ename in target):
                    cw = getattr(entry, "context_window", None)
                    if isinstance(cw, int) and cw > 0:
                        return cw
        except Exception as exc:
            logger.debug("Catalog context_window lookup skipped: %s", exc)
    for prefix, cw in _MODEL_CONTEXT_DEFAULTS:
        if prefix in target:
            return cw
    return 16_384 if is_local else 131_072


def resolve_history_char_budget(
    model_name: Optional[str] = None,
    *,
    context_window: Optional[int] = None,
    gateway: Optional[Any] = None,
    is_local: bool = False,
    purpose: str = "chat",
) -> int:
    """Compute a sensible character budget for conversation history based on model context size."""
    cw = context_window if (isinstance(context_window, int) and context_window > 0) else resolve_model_context_window(
        model_name, gateway=gateway, is_local=is_local
    )
    approx_total_chars = cw * 4
    if purpose == "planner":
        budget = int(approx_total_chars * 0.25)
        return max(4_000, min(48_000, budget))
    budget = int(approx_total_chars * 0.40)
    return max(6_000, min(120_000, budget))


def _normalize_turns(history: Sequence[Any]) -> List[Dict[str, str]]:
    out: List[Dict[str, str]] = []
    for turn in history or ():
        if isinstance(turn, dict):
            role = str(turn.get("role") or "").strip().lower()
            content = str(turn.get("content") or "").strip()
        else:
            role = str(getattr(turn, "role", "") or "").strip().lower()
            content = str(getattr(turn, "content", "") or "").strip()
        if role not in {"user", "assistant"} or not content:
            continue
        if role == "assistant" and _is_stale_vision_refusal(content):
            continue
        out.append({"role": role, "content": content})
    return out


def summarize_older_turns_deterministic(
    older_turns: Sequence[Dict[str, str]],
    *,
    max_chars: int = 3200,
) -> str:
    """Build a compact, structured summary of older conversation turns without losing key entities."""
    if not older_turns:
        return ""
    user_points: List[str] = []
    assistant_points: List[str] = []
    refs: List[str] = []
    seen_refs: set[str] = set()

    for t in older_turns:
        role = str(t.get("role") or "").lower()
        txt = re.sub(r"\s+", " ", str(t.get("content") or "").strip())
        if not txt:
            continue
        for m in re.finditer(r"(?:[A-Za-z]:\\[^\s,;\"']+|https?://[^\s,;\"']+)", txt):
            val = m.group(0).rstrip(".)]")
            if val not in seen_refs and len(refs) < 12:
                seen_refs.add(val)
                refs.append(val)
        snippet = txt[:220] + ("..." if len(txt) > 220 else "")
        if role == "user":
            user_points.append(f"- User: {snippet}")
        elif role == "assistant":
            assistant_points.append(f"- Assistant: {snippet}")

    lines: List[str] = [f"Earlier conversation ({len(older_turns)} message(s) summarized):"]
    if refs:
        lines.append("Referenced paths/URLs: " + ", ".join(refs[:8]))
    # Interleave up to 10 most informative user/assistant points (prioritizing earliest + latest of the older slice)
    combined: List[str] = []
    u_idx = 0
    a_idx = 0
    while (u_idx < len(user_points) or a_idx < len(assistant_points)) and len(combined) < 16:
        if u_idx < len(user_points):
            combined.append(user_points[u_idx])
            u_idx += 1
        if a_idx < len(assistant_points) and len(combined) < 16:
            combined.append(assistant_points[a_idx])
            a_idx += 1
    lines.extend(combined)
    summary = "\n".join(lines).strip()
    if len(summary) > max_chars:
        summary = summary[: max(200, max_chars - 3)].rstrip() + "..."
    return summary


async def summarize_older_turns_async(
    older_turns: Sequence[Dict[str, str]],
    *,
    conversation_id: Optional[str] = None,
    gateway: Optional[Any] = None,
    is_local: bool = False,
    max_chars: int = 3200,
) -> str:
    """Summarize older conversation turns using ModelGateway (with caching and deterministic fallback)."""
    if not older_turns:
        return ""
    norm_turns = _normalize_turns(older_turns)
    if not norm_turns:
        return ""

    digest_src = "\n".join(f"{t['role']}:{t['content']}" for t in norm_turns)
    cache_key = (str(conversation_id or "default"), hashlib.sha256(digest_src.encode("utf-8")).hexdigest()[:24])
    cached = _SUMMARY_CACHE.get(cache_key)
    if cached is not None:
        return cached

    summary = ""
    if gateway is not None and hasattr(gateway, "generate"):
        try:
            from sunday.intelligence.task_classifier import PrivacyLevel, TaskClassifier

            transcript_lines = [
                f"{t['role'].title()}: {t['content'][:600]}"
                for t in norm_turns[-40:]
            ]
            transcript = "\n".join(transcript_lines)[:12000]
            has_private = is_local or (
                TaskClassifier.classify(transcript).privacy_level in {PrivacyLevel.PRIVATE, PrivacyLevel.SENSITIVE}
            )
            prompt = (
                "Summarize the earlier conversation turns below concisely so the assistant retains all key facts, "
                "user goals, corrections/preferences, decisions, file paths, URLs, and unresolved items. "
                "Use crisp bullet points under 250 words.\n\n"
                f"{transcript}\n\nConcise Summary:"
            )
            gen_kwargs: Dict[str, Any] = {
                "prompt": prompt,
                "provider": "auto",
                "temperature": 0.1,
                "max_tokens": 450,
            }
            if has_private:
                gen_kwargs["operating_mode"] = "local"
                gen_kwargs["hints"] = {"privacy_level": "private", "category": "summarization"}
            res = await gateway.generate(**gen_kwargs)
            cand = (res.text if hasattr(res, "text") else str(res)).strip()
            if cand:
                summary = cand[:max_chars]
        except Exception as exc:
            logger.debug("LLM history summarization fell back to deterministic summary: %s", exc)

    if not summary:
        summary = summarize_older_turns_deterministic(norm_turns, max_chars=max_chars)

    if len(_SUMMARY_CACHE) >= _SUMMARY_CACHE_MAX:
        _SUMMARY_CACHE.clear()
    _SUMMARY_CACHE[cache_key] = summary
    return summary


def compact_conversation_history(
    history: Sequence[Any],
    *,
    max_chars: int = 32_000,
    max_single_message_chars: Optional[int] = None,
    summary_max_chars: int = 3200,
    precomputed_summary: Optional[str] = None,
) -> tuple[Optional[str], List[Dict[str, str]], List[Dict[str, str]]]:
    """Keep as many recent turns as fit in ``max_chars`` and summarize any older overflow turns."""
    turns = _normalize_turns(history)
    if not turns:
        return None, [], []

    budget = max(2_000, int(max_chars))
    single_cap = max_single_message_chars or min(16_000, max(2_400, budget // 3))

    kept_rev: List[Dict[str, str]] = []
    used_chars = 0
    split_idx = len(turns)

    # First pass: walk newest -> oldest keeping as many turns as fit inside budget
    for idx in range(len(turns) - 1, -1, -1):
        t = turns[idx]
        content = t["content"]
        if len(content) > single_cap:
            content = content[: single_cap - 3].rstrip() + "..."
        turn_len = len(content) + 16
        # Reserve space for older summary if there are older turns before idx
        reserve = min(summary_max_chars, budget // 4) if idx > 0 else 0
        if kept_rev and (used_chars + turn_len + reserve > budget):
            break
        if not kept_rev and turn_len > budget:
            content = content[: max(400, budget - reserve - 20)].rstrip() + "..."
            turn_len = len(content) + 16
        kept_rev.append({"role": t["role"], "content": content})
        used_chars += turn_len
        split_idx = idx

    kept_recent = list(reversed(kept_rev))
    older_turns = turns[:split_idx]
    older_summary: Optional[str] = None
    if precomputed_summary and precomputed_summary.strip():
        older_summary = precomputed_summary.strip()[:summary_max_chars]
    elif older_turns:
        older_summary = summarize_older_turns_deterministic(
            older_turns,
            max_chars=min(summary_max_chars, max(600, budget // 4)),
        )

    return older_summary, kept_recent, older_turns


async def prepare_history_for_stream(
    *,
    history: Sequence[Any],
    personal_context: Optional[Dict[str, Any]],
    target_model: Optional[str],
    gateway: Optional[Any],
    is_local: bool,
    conversation_id: Optional[str],
) -> tuple[int, Optional[str]]:
    """Resolve model context window and summarize any older overflow turns for stream_conversation."""
    model_cw = resolve_model_context_window(target_model, gateway=gateway, is_local=is_local)
    raw_hist = history or (personal_context or {}).get("persisted_history") or []
    _, _, overflow_turns = compact_conversation_history(
        raw_hist,
        max_chars=resolve_history_char_budget(context_window=model_cw, is_local=is_local, purpose="chat"),
    )
    older_summary = (
        await summarize_older_turns_async(
            overflow_turns,
            conversation_id=conversation_id,
            gateway=gateway,
            is_local=is_local,
        )
        if overflow_turns
        else None
    )
    return model_cw, older_summary
