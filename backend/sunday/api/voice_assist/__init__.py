"""Modular pipeline stages for the /voice/fast-assist endpoint."""
from sunday.api.voice_assist.commands import (
    handle_mode_switch_command,
    handle_parsed_voice_command,
)
from sunday.api.voice_assist.context import (
    VoiceAssistContext,
    finish_voice_response,
    format_rolling_history,
    load_voice_memory_context,
    save_voice_memory_turn,
    summarize_with_gateway,
)
from sunday.api.voice_assist.fallback import handle_unmatched_voice_request
from sunday.api.voice_assist.queries import (
    answer_conversational_query,
    answer_screen_query,
    build_voice_draw_instruction,
    extract_voice_draw_ops,
    is_draw_or_visual_request,
    is_screen_related_query,
)
from sunday.api.voice_assist.research import fetch_realtime_research
from sunday.api.voice_assist.walkthrough import handle_walkthrough_scroll_reply

__all__ = [
    "VoiceAssistContext",
    "answer_conversational_query",
    "answer_screen_query",
    "build_voice_draw_instruction",
    "extract_voice_draw_ops",
    "fetch_realtime_research",
    "finish_voice_response",
    "format_rolling_history",
    "handle_mode_switch_command",
    "handle_parsed_voice_command",
    "handle_unmatched_voice_request",
    "handle_walkthrough_scroll_reply",
    "is_draw_or_visual_request",
    "is_screen_related_query",
    "load_voice_memory_context",
    "save_voice_memory_turn",
    "summarize_with_gateway",
]
